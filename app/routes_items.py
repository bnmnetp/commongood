import re

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .models import Category, Item, Loan, LoanStatus, User
from .notify import notify
from .photos import PhotoError, delete_photo, save_photo
from .security import search_limiter
from . import services
from .web import check_csrf, current_user, flash, redirect, render

router = APIRouter(dependencies=[Depends(check_csrf)])

PHOTO_NAME = re.compile(r"^[0-9a-f]{32}\.jpg$")


@router.get("/")
def browse(request: Request, q: str = "", category: str = "",
           db: Session = Depends(get_db), user: User = Depends(current_user)):
    if not search_limiter.allow(user.id):
        raise HTTPException(429, "You're searching very quickly. Please wait a minute.")
    items = services.search_items(db, user, q, category)
    return render(request, "items/browse.html", {
        "items": items, "q": q, "category": category,
        "categories": services.active_categories(db)})


def _visible_item(db: Session, item_id: str, user: User) -> Item:
    """Others may only see an item while it's available (or if they're the one borrowing it)."""
    item = db.get(Item, item_id)
    if not item or item.removed:
        raise HTTPException(404)
    if item.owner_id == user.id or services.is_available(db, item):
        return item
    loan = services.active_loan(db, item)
    if loan and loan.borrower_id == user.id:
        return item
    raise HTTPException(404)


@router.get("/items/{item_id}")
def item_detail(item_id: str, request: Request, db: Session = Depends(get_db),
                user: User = Depends(current_user)):
    item = _visible_item(db, item_id, user)
    my_request = db.scalar(select(Loan).where(
        Loan.item_id == item.id, Loan.borrower_id == user.id,
        Loan.status.in_([LoanStatus.requested, LoanStatus.approved, LoanStatus.picked_up])))
    return render(request, "items/detail.html", {
        "item": item, "mine": item.owner_id == user.id, "my_request": my_request,
        "default_days": get_settings().default_loan_days, "max_days": get_settings().max_loan_days})


@router.post("/items/{item_id}/request")
def request_item(item_id: str, request: Request, tasks: BackgroundTasks,
                 loan_days: int = Form(14), message: str = Form(""),
                 db: Session = Depends(get_db), user: User = Depends(current_user)):
    item = _visible_item(db, item_id, user)
    try:
        services.request_loan(db, item, user, loan_days, message)
    except services.LoanError as e:
        flash(request, str(e), "error")
        return redirect(f"/items/{item.id}")
    tasks.add_task(notify, item.owner, "someone would like to borrow your item",
                   f"A neighbor would like to borrow your \"{item.title}\" for {loan_days} days."
                   + (f"\n\nTheir note: {message.strip()}" if message.strip() else "")
                   + "\n\nSign in to Common Good to approve or decline.",
                   sms_body=f"A neighbor wants to borrow your \"{item.title}\". Sign in to approve:")
    flash(request, "Your request was sent. We'll let you know when the owner answers.")
    return redirect("/loans")


# ---------- my things ----------

@router.get("/mine")
def my_items(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    items = list(db.scalars(select(Item).where(Item.owner_id == user.id, ~Item.removed)
                            .order_by(Item.created_at.desc())))
    lent = {i.id: services.active_loan(db, i) for i in items}
    return render(request, "items/mine.html", {"items": items, "lent": lent})


def _own_item(db: Session, item_id: str, user: User) -> Item:
    item = db.get(Item, item_id)
    if not item or item.removed or item.owner_id != user.id:
        raise HTTPException(404)
    return item


def _form_ctx(db, item=None, form=None, errors=None):
    return {"item": item, "form": form or {}, "errors": errors or [],
            "categories": services.active_categories(db)}


async def _read_photo(photo: UploadFile | None) -> bytes | None:
    if photo is None or not photo.filename:
        return None
    data = await photo.read(get_settings().max_photo_bytes + 1)
    return data or None


def _validate(db, title, category_id, condition):
    errors = []
    if not title.strip():
        errors.append("Please give your item a name.")
    if not db.get(Category, category_id):
        errors.append("Please choose a category.")
    if not 1 <= condition <= 5:
        errors.append("Please rate the item's condition.")
    return errors


@router.get("/mine/new")
def new_item_form(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    return render(request, "items/form.html", _form_ctx(db, form={"condition": 4}))


@router.post("/mine/new")
async def new_item(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user),
                   title: str = Form(""), description: str = Form(""), category_id: int = Form(0),
                   condition: int = Form(4), photo: UploadFile | None = File(None)):
    form = {"title": title, "description": description, "category_id": category_id, "condition": condition}
    errors = _validate(db, title, category_id, condition)
    photo_name = None
    if not errors:
        try:
            data = await _read_photo(photo)
            photo_name = save_photo(data) if data else None
        except PhotoError as e:
            errors.append(str(e))
    if errors:
        return render(request, "items/form.html", _form_ctx(db, form=form, errors=errors), 400)
    item = Item(owner_id=user.id, title=title.strip()[:120], description=description.strip()[:4000],
                category_id=category_id, condition=condition, photo=photo_name)
    db.add(item)
    db.commit()
    flash(request, f"\"{item.title}\" is now listed. Thank you for sharing!")
    return redirect("/mine")


@router.get("/mine/{item_id}/edit")
def edit_item_form(item_id: str, request: Request, db: Session = Depends(get_db),
                   user: User = Depends(current_user)):
    item = _own_item(db, item_id, user)
    form = {"title": item.title, "description": item.description,
            "category_id": item.category_id, "condition": item.condition}
    return render(request, "items/form.html", _form_ctx(db, item=item, form=form))


@router.post("/mine/{item_id}/edit")
async def edit_item(item_id: str, request: Request, db: Session = Depends(get_db),
                    user: User = Depends(current_user), title: str = Form(""),
                    description: str = Form(""), category_id: int = Form(0), condition: int = Form(4),
                    remove_photo: bool = Form(False), photo: UploadFile | None = File(None)):
    item = _own_item(db, item_id, user)
    form = {"title": title, "description": description, "category_id": category_id, "condition": condition}
    errors = _validate(db, title, category_id, condition)
    new_photo = None
    if not errors:
        try:
            data = await _read_photo(photo)
            new_photo = save_photo(data) if data else None
        except PhotoError as e:
            errors.append(str(e))
    if errors:
        return render(request, "items/form.html", _form_ctx(db, item=item, form=form, errors=errors), 400)
    if new_photo or remove_photo:
        delete_photo(item.photo)
        item.photo = new_photo
    item.title, item.description = title.strip()[:120], description.strip()[:4000]
    item.category_id, item.condition = category_id, condition
    db.commit()
    flash(request, "Your changes are saved.")
    return redirect("/mine")


@router.post("/mine/{item_id}/pause")
def toggle_pause(item_id: str, request: Request, db: Session = Depends(get_db),
                 user: User = Depends(current_user)):
    item = _own_item(db, item_id, user)
    item.active = not item.active
    db.commit()
    flash(request, f"\"{item.title}\" is " + ("listed again." if item.active else "hidden for now."))
    return redirect("/mine")


@router.post("/mine/{item_id}/remove")
def remove_item(item_id: str, request: Request, tasks: BackgroundTasks, db: Session = Depends(get_db),
                user: User = Depends(current_user)):
    item = _own_item(db, item_id, user)
    if services.active_loan(db, item):
        flash(request, "This item is lent out right now. You can remove it after it comes back.", "error")
        return redirect("/mine")
    for loan in item.loans:
        if loan.status == LoanStatus.requested:
            loan.status = LoanStatus.cancelled
            tasks.add_task(notify, loan.borrower, "an item is no longer available",
                           f"Sorry, \"{item.title}\" is no longer offered for loan.")
    item.removed, item.active = True, False
    delete_photo(item.photo)
    item.photo = None
    db.commit()
    flash(request, f"\"{item.title}\" has been removed.")
    return redirect("/mine")


@router.get("/photos/{name}")
def photo(name: str, user: User = Depends(current_user)):
    path = get_settings().upload_dir / name
    if not PHOTO_NAME.match(name) or not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})
