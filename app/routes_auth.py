from email_validator import EmailNotValidError, validate_email
from fastapi import APIRouter, BackgroundTasks, Depends, Form, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .address import check_address
from .config import get_settings
from .db import get_db
from .models import NotifyBy, User
from .notify import send_email
from .security import (hash_password, login_limiter, make_token, read_token,
                       register_limiter, verify_password)
from .web import check_csrf, current_user, flash, optional_user, redirect, render

router = APIRouter(dependencies=[Depends(check_csrf)])

DAY = 24 * 3600


def _client(request: Request) -> str:
    return request.client.host if request.client else "?"


def _normalize_phone(raw: str) -> str | None:
    digits = "".join(ch for ch in raw if ch.isdigit())
    if not digits:
        return None
    if len(digits) == 10:
        digits = "1" + digits
    return "+" + digits if len(digits) == 11 else ""


def _send_verify(tasks: BackgroundTasks, user: User) -> None:
    link = f"{get_settings().base_url}/verify/{make_token('verify', user.id)}"
    tasks.add_task(send_email, user.email, "Common Good: please confirm your email",
                   f"Hi {user.name},\n\nWelcome to Common Good! Please confirm your email "
                   f"address by opening this link:\n\n{link}\n\nThe link works for 3 days.")


@router.get("/register")
def register_form(request: Request, user=Depends(optional_user)):
    return render(request, "auth/register.html", {"form": {}})


@router.post("/register")
def register(request: Request, tasks: BackgroundTasks, db: Session = Depends(get_db),
             name: str = Form(""), email: str = Form(""), phone: str = Form(""),
             address: str = Form(""), password: str = Form(""), password2: str = Form(""),
             notify_by: str = Form("email"), user=Depends(optional_user)):
    form = {"name": name, "email": email, "phone": phone, "address": address, "notify_by": notify_by}
    errors = []
    if not register_limiter.allow(_client(request)):
        errors.append("Too many sign-up attempts. Please try again in an hour.")
    name = name.strip()
    if not name:
        errors.append("Please enter your name.")
    try:
        email = validate_email(email.strip(), check_deliverability=False).normalized.lower()
    except EmailNotValidError:
        errors.append("Please enter a valid email address.")
    phone_n = _normalize_phone(phone)
    if phone_n == "":
        errors.append("Please enter a 10-digit US phone number, or leave it blank.")
    if notify_by not in {n.value for n in NotifyBy}:
        notify_by = "email"
    if notify_by in ("sms", "both") and not phone_n:
        errors.append("To get text messages, please enter your mobile number.")
    if len(password) < 8:
        errors.append("Please choose a password with at least 8 characters.")
    elif password != password2:
        errors.append("The two passwords don't match.")
    if not address.strip():
        errors.append("Please enter your street address.")
    if errors:
        return render(request, "auth/register.html", {"form": form, "errors": errors}, 400)

    if db.scalar(select(User).where(User.email == email)):
        return render(request, "auth/register.html", {"form": form, "errors": [
            "An account with that email already exists. Try signing in, or reset your password."]}, 400)

    full = address.strip()
    if "indio" not in full.lower():
        full += ", Indio, CA 92201"
    check = check_address(full)
    if check.reason == "unavailable":
        return render(request, "auth/register.html", {"form": form, "errors": [
            "We couldn't check your address just now. Please try again in a few minutes."]}, 503)
    if check.reason == "not_found":
        return render(request, "auth/register.html", {"form": form, "errors": [
            "We couldn't find that address. Please check the house number and street name."]}, 400)
    if not check.ok:
        return render(request, "auth/not_eligible.html", {}, 403)

    user = User(name=name, email=email, phone=phone_n, password_hash=hash_password(password),
                street_address=check.normalized, address_verified=True,
                notify_by=NotifyBy(notify_by))
    db.add(user)
    db.commit()
    _send_verify(tasks, user)
    request.session["uid"] = user.id
    return render(request, "auth/check_email.html", {"email": email, "user": None})


@router.get("/verify/{token}")
def verify(token: str, request: Request, db: Session = Depends(get_db)):
    uid = read_token("verify", token, 3 * DAY)
    user = db.get(User, uid) if uid else None
    if not user:
        flash(request, "That confirmation link has expired. Sign in and we'll send a new one.", "error")
        return redirect("/login")
    user.email_verified = True
    db.commit()
    request.session["uid"] = user.id
    flash(request, f"Thanks, {user.name}! Your email is confirmed. Welcome to Common Good.")
    return redirect("/")


@router.get("/login")
def login_form(request: Request, user=Depends(optional_user)):
    return render(request, "auth/login.html", {"email": ""})


@router.post("/login")
def login(request: Request, tasks: BackgroundTasks, db: Session = Depends(get_db),
          email: str = Form(""), password: str = Form(""), user=Depends(optional_user)):
    email = email.strip().lower()
    if not login_limiter.allow(f"{_client(request)}:{email}"):
        return render(request, "auth/login.html", {"email": email, "errors": [
            "Too many attempts. Please wait 15 minutes, or reset your password."]}, 429)
    found = db.scalar(select(User).where(User.email == email))
    if not found or not verify_password(password, found.password_hash):
        return render(request, "auth/login.html", {"email": email, "errors": [
            "That email and password don't match our records."]}, 400)
    if not found.is_active:
        return render(request, "auth/login.html", {"email": email, "errors": [
            "This account is paused. Please contact a Common Good volunteer."]}, 403)
    request.session.clear()
    request.session["uid"] = found.id
    if not found.email_verified:
        _send_verify(tasks, found)
        return render(request, "auth/check_email.html", {"email": found.email, "user": None})
    return redirect(request.query_params.get("next") or "/")


@router.post("/logout")
def logout(request: Request):
    request.session.clear()
    return redirect("/login")


@router.get("/forgot")
def forgot_form(request: Request, user=Depends(optional_user)):
    return render(request, "auth/forgot.html")


@router.post("/forgot")
def forgot(request: Request, tasks: BackgroundTasks, db: Session = Depends(get_db),
           email: str = Form(""), user=Depends(optional_user)):
    found = db.scalar(select(User).where(User.email == email.strip().lower()))
    if found and register_limiter.allow(f"reset:{found.id}"):
        # Bind the token to the current hash so it stops working once used.
        link = f"{get_settings().base_url}/reset/{make_token('reset', found.id + ':' + found.password_hash[-12:])}"
        tasks.add_task(send_email, found.email, "Common Good: reset your password",
                       f"Hi {found.name},\n\nTo choose a new password, open this link:\n\n{link}\n\n"
                       "It works for 2 hours. If you didn't ask for this, you can ignore this email.")
    flash(request, "If that email is registered, we've sent a link to reset your password.")
    return redirect("/login")


def _reset_user(db: Session, token: str) -> User | None:
    data = read_token("reset", token, 2 * 3600)
    if not data or ":" not in data:
        return None
    uid, tail = data.split(":", 1)
    user = db.get(User, uid)
    return user if user and user.password_hash[-12:] == tail else None


@router.get("/reset/{token}")
def reset_form(token: str, request: Request, db: Session = Depends(get_db), user=Depends(optional_user)):
    if not _reset_user(db, token):
        flash(request, "That reset link has expired. Please ask for a new one.", "error")
        return redirect("/forgot")
    return render(request, "auth/reset.html", {"token": token})


@router.post("/reset/{token}")
def reset(token: str, request: Request, db: Session = Depends(get_db),
          password: str = Form(""), password2: str = Form(""), user=Depends(optional_user)):
    found = _reset_user(db, token)
    if not found:
        flash(request, "That reset link has expired. Please ask for a new one.", "error")
        return redirect("/forgot")
    if len(password) < 8 or password != password2:
        return render(request, "auth/reset.html", {"token": token, "errors": [
            "Please enter the same password twice, at least 8 characters."]}, 400)
    found.password_hash = hash_password(password)
    found.email_verified = True  # they proved they can read the inbox
    db.commit()
    request.session.clear()
    request.session["uid"] = found.id
    flash(request, "Your password has been changed.")
    return redirect("/")


@router.get("/profile")
def profile_form(request: Request, user: User = Depends(current_user)):
    return render(request, "auth/profile.html")


@router.post("/profile")
def profile(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user),
            name: str = Form(""), phone: str = Form(""), notify_by: str = Form("email")):
    phone_n = _normalize_phone(phone)
    errors = []
    if not name.strip():
        errors.append("Please enter your name.")
    if phone_n == "":
        errors.append("Please enter a 10-digit US phone number, or leave it blank.")
    if notify_by in ("sms", "both") and not phone_n:
        errors.append("To get text messages, please enter your mobile number.")
    if notify_by not in {n.value for n in NotifyBy}:
        errors.append("Please choose how you'd like to be notified.")
    if errors:
        return render(request, "auth/profile.html", {"errors": errors}, 400)
    user.name, user.phone, user.notify_by = name.strip(), phone_n, NotifyBy(notify_by)
    db.commit()
    flash(request, "Your settings are saved.")
    return redirect("/profile")
