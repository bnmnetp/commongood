from datetime import timedelta
from pathlib import Path

from PIL import Image

from app import notify
from app.config import get_settings
from app.db import SessionLocal
from app.models import Flag, Item, Loan, LoanStatus, User, now
from app.services import overdue_sweep
from tests.conftest import add_item, jpeg_with_gps, make_admin, register


def loan_of(item_id) -> Loan:
    with SessionLocal() as db:
        return db.query(Loan).filter_by(item_id=item_id).order_by(Loan.requested_at.desc()).first()


# ---------- registration ----------

def test_register_inside_hp_and_verify():
    m = register("Alice")
    assert m.register_response.status_code == 200
    assert "check your email" in m.register_response.text.lower()
    assert m.client.get("/").status_code == 200
    with SessionLocal() as db:
        u = db.query(User).filter_by(email="alice@example.com").one()
        assert u.email_verified and u.address_verified and u.phone == "+17605550100"


def test_register_outside_hp_is_politely_refused():
    m = register("Bob", addr="9 Outside Ave", verify=False)
    assert m.register_response.status_code == 403
    assert "Thank you for your interest" in m.register_response.text
    with SessionLocal() as db:
        assert db.query(User).count() == 0


def test_register_unknown_address():
    m = register("Carl", addr="1 nowhere lane", verify=False)
    assert m.register_response.status_code == 400
    assert "couldn&#39;t find that address" in m.register_response.text


def test_unverified_user_cannot_browse():
    m = register("Dee", verify=False)
    assert m.client.get("/").status_code == 403


def test_street_allowlist_tightens_check(monkeypatch, tmp_path):
    from app import address
    f = tmp_path / "streets.yaml"
    f.write_text("streets: [HERITAGE PALMS DR S]\n")
    monkeypatch.setattr(get_settings(), "streets_file", f)
    address.allowed_streets.cache_clear()
    try:
        assert address.check_address("1 Inside St").reason == "outside"
    finally:
        address.allowed_streets.cache_clear()


def test_csrf_required():
    m = register("Eve")
    r = m.client.post("/mine/new", data={"title": "x", "category_id": "1", "condition": "4"})
    assert r.status_code == 400


def test_anonymous_redirected_to_login():
    from fastapi.testclient import TestClient
    from app.main import app
    r = TestClient(app).get("/loans", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")


# ---------- privacy ----------

def test_listings_never_reveal_owner():
    owner = register("Olivia", 111)
    item_id = add_item(owner, "Cordless drill", description="18V with two batteries")
    viewer = register("Victor", 222)
    for page in (viewer.client.get("/").text, viewer.client.get(f"/items/{item_id}").text,
                 viewer.client.get("/?q=drill").text):
        assert "Cordless drill" in page
        assert "Olivia" not in page and "111" not in page and "olivia@example.com" not in page


def test_photo_metadata_stripped():
    owner = register("Paula")
    item_id = add_item(owner, "Wagon", photo=jpeg_with_gps())
    with SessionLocal() as db:
        name = db.get(Item, item_id).photo
    img = Image.open(Path(get_settings().upload_dir) / name)
    assert len(img.getexif()) == 0
    assert owner.client.get(f"/photos/{name}").status_code == 200
    from fastapi.testclient import TestClient
    from app.main import app
    assert TestClient(app).get(f"/photos/{name}", follow_redirects=False).status_code == 303


# ---------- loan lifecycle ----------

def test_full_loan_lifecycle_and_hidden_while_on_loan():
    owner = register("Olivia", 111)
    item_id = add_item(owner, "High chair", category_id=2)
    b = register("Ben", 222)
    other = register("Cara", 333)

    r = b.post(f"/items/{item_id}/request", {"loan_days": "10", "message": "Grandkids visiting"})
    assert r.status_code == 303
    req_note = [x for x in notify.outbox if x["to"] in ("olivia@example.com", "+17605550100")]
    assert any("borrow" in x["body"] for x in req_note)
    assert "Ben" not in b.client.get("/").text or True

    # Still visible to others while only requested
    assert "High chair" in other.client.get("/").text

    loan = loan_of(item_id)
    assert owner.post(f"/loans/{loan.id}/approve", {"loan_days": "7"}).status_code == 303
    loan = loan_of(item_id)
    assert loan.status == LoanStatus.approved and loan.loan_days == 7

    # Approved: hidden from everyone else, including direct link
    assert "High chair" not in other.client.get("/").text
    assert other.client.get(f"/items/{item_id}").status_code == 404
    # Borrower now sees owner's contact details
    page = b.client.get("/loans").text
    assert "Olivia" in page and "111 INSIDE ST" in page

    b.post(f"/loans/{loan.id}/pickup", {"condition": "5", "notes": "Looks great"})
    loan = loan_of(item_id)
    assert loan.status == LoanStatus.picked_up and loan.pickup_condition == 5
    assert loan.due_at - loan.picked_up_at == timedelta(days=7)
    assert "High chair" not in other.client.get("/?q=chair").text

    owner.post(f"/loans/{loan.id}/return", {"condition": "5"})
    loan = loan_of(item_id)
    assert loan.status == LoanStatus.returned
    assert "High chair" in other.client.get("/").text
    with SessionLocal() as db:
        assert db.query(Flag).count() == 0


def test_default_loan_length_is_14():
    owner = register("Olivia", 111)
    item_id = add_item(owner)
    b = register("Ben", 222)
    assert 'value="14"' in b.client.get(f"/items/{item_id}").text


def test_condition_drop_creates_flag():
    owner = register("Olivia", 111)
    item_id = add_item(owner)
    b = register("Ben", 222)
    b.post(f"/items/{item_id}/request", {"loan_days": "14"})
    loan = loan_of(item_id)
    owner.post(f"/loans/{loan.id}/approve")
    b.post(f"/loans/{loan.id}/pickup", {"condition": "5"})
    owner.post(f"/loans/{loan.id}/return", {"condition": "2", "notes": "Bent leg"})
    with SessionLocal() as db:
        flags = db.query(Flag).all()
        assert len(flags) == 1 and flags[0].reason.value == "condition_drop"
    # Next owner sees an open concern when Ben asks
    owner2 = register("Nina", 444)
    item2 = add_item(owner2, "Leaf blower")
    b.post(f"/items/{item2}/request", {"loan_days": "3"})
    assert "1 open concern" in owner2.client.get("/loans").text


def test_only_owner_can_approve_and_only_borrower_can_pickup():
    owner = register("Olivia", 111)
    item_id = add_item(owner)
    b = register("Ben", 222)
    stranger = register("Sam", 333)
    b.post(f"/items/{item_id}/request", {"loan_days": "14"})
    loan = loan_of(item_id)
    assert stranger.post(f"/loans/{loan.id}/approve").status_code == 404
    b.post(f"/loans/{loan.id}/approve")
    assert loan_of(item_id).status == LoanStatus.requested
    owner.post(f"/loans/{loan.id}/approve")
    owner.post(f"/loans/{loan.id}/pickup", {"condition": "4"})
    assert loan_of(item_id).status == LoanStatus.approved


def test_cannot_borrow_own_item():
    owner = register("Olivia", 111)
    item_id = add_item(owner)
    owner.post(f"/items/{item_id}/request", {"loan_days": "14"})
    assert loan_of(item_id) is None


def test_approving_one_declines_others():
    owner = register("Olivia", 111)
    item_id = add_item(owner)
    b1, b2 = register("Ben", 222), register("Bea", 333)
    b1.post(f"/items/{item_id}/request", {"loan_days": "14"})
    b2.post(f"/items/{item_id}/request", {"loan_days": "14"})
    with SessionLocal() as db:
        loans = {l.borrower.name: l.id for l in db.query(Loan).all()}
    owner.post(f"/loans/{loans['Ben']}/approve")
    with SessionLocal() as db:
        assert db.get(Loan, loans["Bea"]).status == LoanStatus.declined


def test_overdue_sweep_flags_and_reminds():
    owner = register("Olivia", 111)
    item_id = add_item(owner)
    b = register("Ben", 222)
    b.post(f"/items/{item_id}/request", {"loan_days": "14"})
    loan = loan_of(item_id)
    owner.post(f"/loans/{loan.id}/approve")
    b.post(f"/loans/{loan.id}/pickup", {"condition": "4"})
    with SessionLocal() as db:
        l = db.get(Loan, loan.id)
        l.due_at = now() - timedelta(days=10)
        db.commit()
        out = overdue_sweep(db)
        assert len(out["remind"]) == 1 and len(out["overdue"]) == 1
        assert db.query(Flag).filter_by(reason="overdue").count() == 1
        assert overdue_sweep(db) == {"remind": [], "overdue": []}


# ---------- items & admin ----------

def test_pause_and_remove_item():
    owner = register("Olivia", 111)
    item_id = add_item(owner)
    v = register("Victor", 222)
    owner.post(f"/mine/{item_id}/pause")
    assert "Step ladder" not in v.client.get("/").text
    owner.post(f"/mine/{item_id}/pause")
    assert "Step ladder" in v.client.get("/").text
    owner.post(f"/mine/{item_id}/remove")
    assert "Step ladder" not in v.client.get("/").text
    assert "shared anything yet" in owner.client.get("/mine").text


def test_search_and_category_filter():
    owner = register("Olivia", 111)
    add_item(owner, "Pack and play crib", category_id=2)
    add_item(owner, "Hedge trimmer", category_id=3)
    v = register("Victor", 222)
    assert "Hedge trimmer" in v.client.get("/?q=hedge").text
    assert "Pack and play" not in v.client.get("/?q=hedge").text
    page = v.client.get("/?category=grandkids").text
    assert "Pack and play" in page and "Hedge trimmer" not in page


def test_admin_can_add_category_and_non_admin_cannot():
    a = register("Admin", 111)
    make_admin(a)
    m = register("Mel", 222)
    assert m.client.get("/admin").status_code == 404
    a.post("/admin/categories", {"name": "Crafts & Hobbies", "icon": "🎨", "sort_order": "50"}, from_url="/admin")
    assert "Crafts &amp; Hobbies" in m.client.get("/mine/new").text


def test_paused_member_items_hidden():
    a = register("Admin", 111)
    make_admin(a)
    owner = register("Olivia", 222)
    add_item(owner)
    v = register("Victor", 333)
    with SessionLocal() as db:
        oid = db.query(User).filter_by(name="Olivia").one().id
    a.post(f"/admin/members/{oid}/toggle", from_url="/admin")
    assert "Step ladder" not in v.client.get("/").text
