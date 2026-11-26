from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import get_db
from .models import Item, Loan, LoanStatus, User
from .notify import notify
from . import services
from .web import check_csrf, current_user, flash, redirect, render

router = APIRouter(prefix="/loans", dependencies=[Depends(check_csrf)])

OPEN = [LoanStatus.requested, LoanStatus.approved, LoanStatus.picked_up]


@router.get("")
def loans_page(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    lending = list(db.scalars(select(Loan).join(Item).where(Item.owner_id == user.id, Loan.status.in_(OPEN))
                              .order_by(Loan.requested_at)))
    borrowing = list(db.scalars(select(Loan).where(Loan.borrower_id == user.id, Loan.status.in_(OPEN))
                                .order_by(Loan.requested_at)))
    history = list(db.scalars(select(Loan).join(Item).where(
        (Item.owner_id == user.id) | (Loan.borrower_id == user.id), ~Loan.status.in_(OPEN))
        .order_by(Loan.requested_at.desc()).limit(30)))
    records = {l.borrower_id: services.borrower_record(db, l.borrower)
               for l in lending if l.status == LoanStatus.requested}
    return render(request, "loans/index.html", {
        "lending": lending, "borrowing": borrowing, "history": history, "records": records})


def _loan(db: Session, loan_id: str, user: User) -> Loan:
    loan = db.get(Loan, loan_id)
    if not loan or user.id not in (loan.borrower_id, loan.item.owner_id):
        raise HTTPException(404)
    return loan


def _act(request, fn, *args):
    try:
        return fn(*args), True
    except services.LoanError as e:
        flash(request, str(e), "error")
        return None, False


@router.post("/{loan_id}/approve")
def approve(loan_id: str, request: Request, tasks: BackgroundTasks, loan_days: int = Form(0),
            db: Session = Depends(get_db), user: User = Depends(current_user)):
    loan = _loan(db, loan_id, user)
    declined, ok = _act(request, services.approve_loan, db, loan, user, loan_days or None)
    if ok:
        owner = loan.item.owner
        tasks.add_task(notify, loan.borrower, "your request was approved",
                       f"Good news! {owner.name} said yes to lending you \"{loan.item.title}\" "
                       f"for {loan.loan_days} days.\n\nPickup at: {owner.street_address}\n"
                       f"Phone: {owner.phone or 'not given'}\nEmail: {owner.email}\n\n"
                       "Please get in touch to arrange a time. When you pick it up, sign in and "
                       "tap \"I picked it up\" to rate its condition.",
                       sms_body=f"{owner.name} approved your request for \"{loan.item.title}\". "
                                "Sign in for pickup details:")
        for other in declined:
            tasks.add_task(notify, other.borrower, "an item isn't available",
                           f"Sorry, \"{other.item.title}\" was lent to another neighbor.")
        flash(request, f"Approved. {loan.borrower.name} can now see your contact details to arrange pickup.")
    return redirect("/loans")


@router.post("/{loan_id}/decline")
def decline(loan_id: str, request: Request, tasks: BackgroundTasks,
            db: Session = Depends(get_db), user: User = Depends(current_user)):
    loan = _loan(db, loan_id, user)
    _, ok = _act(request, services.decline_loan, db, loan, user)
    if ok:
        tasks.add_task(notify, loan.borrower, "about your request",
                       f"Sorry, \"{loan.item.title}\" isn't available this time.")
        flash(request, "Request declined.")
    return redirect("/loans")


@router.post("/{loan_id}/cancel")
def cancel(loan_id: str, request: Request, tasks: BackgroundTasks,
           db: Session = Depends(get_db), user: User = Depends(current_user)):
    loan = _loan(db, loan_id, user)
    _, ok = _act(request, services.cancel_loan, db, loan, user)
    if ok:
        other = loan.item.owner if user.id == loan.borrower_id else loan.borrower
        tasks.add_task(notify, other, "a loan was called off",
                       f"The loan of \"{loan.item.title}\" was cancelled by {user.name}.")
        flash(request, "Cancelled.")
    return redirect("/loans")


@router.post("/{loan_id}/pickup")
def pickup(loan_id: str, request: Request, tasks: BackgroundTasks, condition: int = Form(0),
           notes: str = Form(""), db: Session = Depends(get_db), user: User = Depends(current_user)):
    loan = _loan(db, loan_id, user)
    _, ok = _act(request, services.record_pickup, db, loan, user, condition, notes)
    if ok:
        tasks.add_task(notify, loan.item.owner, "your item was picked up",
                       f"{user.name} picked up \"{loan.item.title}\" and rated it {condition}/5. "
                       f"It's due back {loan.due_at:%A, %B %d}.")
        flash(request, f"Enjoy! Please return it by {loan.due_at:%A, %B %d}.")
    return redirect("/loans")


@router.post("/{loan_id}/return")
def returned(loan_id: str, request: Request, tasks: BackgroundTasks, condition: int = Form(0),
             notes: str = Form(""), db: Session = Depends(get_db), user: User = Depends(current_user)):
    loan = _loan(db, loan_id, user)
    _, ok = _act(request, services.record_return, db, loan, user, condition, notes)
    if ok:
        tasks.add_task(notify, loan.borrower, "thanks for returning",
                       f"{user.name} confirmed \"{loan.item.title}\" is back. Thanks for being a good neighbor!")
        flash(request, f"Thanks! \"{loan.item.title}\" is available to borrow again.")
    return redirect("/loans")
