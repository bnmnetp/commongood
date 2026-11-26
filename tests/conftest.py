import io
import os
import re
import tempfile
from pathlib import Path

_tmp = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/test.db"
os.environ["UPLOAD_DIR"] = f"{_tmp}/uploads"
os.environ["SMTP_HOST"] = ""
os.environ["TWILIO_ACCOUNT_SID"] = ""

import pytest
from fastapi.testclient import TestClient

from app import address, notify, security
from app.db import Base, SessionLocal, engine
from app.main import app, init_db
from app.models import User

CLUB = (33.726161, -116.262078)


def fake_geocode(addr: str):
    """'1 Inside St' is in HP, '9 Outside Ave' is ~3 miles away, 'nowhere' isn't found."""
    a = addr.lower()
    if "nowhere" in a:
        return None
    if "outside" in a:
        return address.GeocodeResult("9 OUTSIDE AVE, INDIO, CA, 92201", "OUTSIDE AVE", CLUB[0] + 0.045, CLUB[1])
    num = a.split()[0]
    return address.GeocodeResult(f"{num} INSIDE ST, INDIO, CA, 92201", "INSIDE ST", CLUB[0] + 0.005, CLUB[1])


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(address, "geocode", fake_geocode)
    Base.metadata.drop_all(engine)
    init_db()
    notify.outbox.clear()
    for lim in (security.login_limiter, security.register_limiter, security.search_limiter):
        lim.reset()
    yield


def csrf_of(client: TestClient, url: str) -> str:
    html = client.get(url).text
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


class Member:
    def __init__(self, name: str, house: int):
        self.client = TestClient(app)
        self.name = name
        self.email = f"{name.lower()}@example.com"
        self.house = house

    def csrf(self, url="/profile"):
        return csrf_of(self.client, url)

    def post(self, url, data=None, files=None, from_url="/profile"):
        data = dict(data or {})
        data["csrf"] = self.csrf(from_url)
        return self.client.post(url, data=data, files=files, follow_redirects=False)


def register(name: str, house: int = 100, addr: str | None = None, verify: bool = True) -> Member:
    m = Member(name, house)
    token = csrf_of(m.client, "/register")
    r = m.client.post("/register", data={
        "csrf": token, "name": name, "email": m.email, "phone": "760-555-0100",
        "address": addr or f"{house} Inside St", "password": "longenough", "password2": "longenough",
        "notify_by": "both"}, follow_redirects=False)
    m.register_response = r
    if verify and r.status_code == 200:
        link = next(x for x in notify.outbox if x["to"] == m.email and "confirm" in x["subject"])["body"]
        path = re.search(r"http://[^/]+(/verify/\S+)", link).group(1)
        m.client.get(path)
    return m


def make_admin(m: Member):
    with SessionLocal() as db:
        u = db.query(User).filter_by(email=m.email).one()
        u.is_admin = True
        db.commit()


def jpeg_with_gps() -> bytes:
    from PIL import Image
    img = Image.new("RGB", (40, 30), "red")
    exif = img.getexif()
    exif[0x8825] = {2: (33.0, 43.0, 34.0), 4: (116.0, 15.0, 43.0)}  # GPS IFD
    exif[0x010F] = "PhoneMaker"
    buf = io.BytesIO()
    img.save(buf, "JPEG", exif=exif)
    return buf.getvalue()


def add_item(m: Member, title="Step ladder", category_id=1, photo: bytes | None = None, description=""):
    files = {"photo": ("p.jpg", photo, "image/jpeg")} if photo else {"photo": ("", b"", "application/octet-stream")}
    r = m.post("/mine/new", {"title": title, "description": description, "category_id": str(category_id),
                             "condition": "4"}, files=files)
    assert r.status_code == 303, r.text
    from app.models import Item
    with SessionLocal() as db:
        return db.query(Item).filter_by(title=title).order_by(Item.created_at.desc()).first().id
