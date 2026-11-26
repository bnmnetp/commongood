import re

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .db import get_db
from .models import Category, Flag, Item, Loan, User, now
from .web import admin_user, check_csrf, flash, redirect, render

router = APIRouter(prefix="/admin", dependencies=[Depends(check_csrf)])


@router.get("")
def admin_home(request: Request, db: Session = Depends(get_db), admin: User = Depends(admin_user)):
    open_flags = list(db.scalars(select(Flag).where(Flag.resolved_at.is_(None)).order_by(Flag.created_at.desc())))
    stats = {
        "members": db.scalar(select(func.count()).select_from(User)),
        "items": db.scalar(select(func.count()).select_from(Item).where(~Item.removed)),
        "loans": db.scalar(select(func.count()).select_from(Loan)),
    }
    return render(request, "admin/index.html", {"flags": open_flags, "stats": stats})


@router.post("/flags/{flag_id}/resolve")
def resolve_flag(flag_id: int, request: Request, resolution: str = Form(""),
                 db: Session = Depends(get_db), admin: User = Depends(admin_user)):
    flag = db.get(Flag, flag_id)
    if not flag:
        raise HTTPException(404)
    flag.resolved_at, flag.resolution = now(), f"{admin.name}: {resolution.strip()}"
    db.commit()
    flash(request, "Flag resolved.")
    return redirect("/admin")


@router.get("/members")
def members(request: Request, q: str = "", db: Session = Depends(get_db), admin: User = Depends(admin_user)):
    stmt = select(User).order_by(User.name)
    if q:
        stmt = stmt.where(func.lower(User.name).like(f"%{q.lower()}%") | func.lower(User.email).like(f"%{q.lower()}%"))
    users = list(db.scalars(stmt.limit(300)))
    flag_counts = dict(db.execute(select(Flag.user_id, func.count()).group_by(Flag.user_id)).all())
    return render(request, "admin/members.html", {"members": users, "q": q, "flag_counts": flag_counts})


@router.post("/members/{user_id}/toggle")
def toggle_member(user_id: str, request: Request, db: Session = Depends(get_db),
                  admin: User = Depends(admin_user)):
    member = db.get(User, user_id)
    if not member or member.id == admin.id:
        raise HTTPException(404)
    member.is_active = not member.is_active
    db.commit()
    flash(request, f"{member.name} is now " + ("active." if member.is_active else "paused. Their items are hidden."))
    return redirect("/admin/members")


@router.get("/categories")
def categories(request: Request, db: Session = Depends(get_db), admin: User = Depends(admin_user)):
    cats = list(db.scalars(select(Category).order_by(Category.sort_order, Category.name)))
    return render(request, "admin/categories.html", {"categories": cats})


@router.post("/categories")
def add_category(request: Request, name: str = Form(""), icon: str = Form(""), sort_order: int = Form(100),
                 db: Session = Depends(get_db), admin: User = Depends(admin_user)):
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if not slug:
        flash(request, "Please enter a category name.", "error")
    elif db.scalar(select(Category).where(Category.slug == slug)):
        flash(request, "That category already exists.", "error")
    else:
        db.add(Category(slug=slug, name=name.strip(), icon=icon.strip()[:16], sort_order=sort_order))
        db.commit()
        flash(request, f"Added \"{name.strip()}\".")
    return redirect("/admin/categories")


@router.post("/categories/{cat_id}")
def update_category(cat_id: int, request: Request, name: str = Form(""), icon: str = Form(""),
                    sort_order: int = Form(100), active: bool = Form(False),
                    db: Session = Depends(get_db), admin: User = Depends(admin_user)):
    cat = db.get(Category, cat_id)
    if not cat:
        raise HTTPException(404)
    if name.strip():
        cat.name = name.strip()
    cat.icon, cat.sort_order, cat.active = icon.strip()[:16], sort_order, active
    db.commit()
    flash(request, f"Saved \"{cat.name}\".")
    return redirect("/admin/categories")
