"""Business rules: availability, the loan lifecycle, ratings and flags."""

from datetime import timedelta

import yaml
from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from .config import get_settings
from .models import (ACTIVE_LOAN_STATES, Category, Flag, FlagReason, Item, Loan,
                     LoanStatus, User, now)


class LoanError(Exception):
    pass


# ---------- categories ----------

def seed_categories(db: Session) -> None:
    """Add any categories from categories.yaml that aren't in the database yet."""
    path = get_settings().categories_file
    entries = yaml.safe_load(path.read_text()) if path.exists() else []
    existing = set(db.scalars(select(Category.slug)))
    for i, c in enumerate(entries or []):
        if c["slug"] not in existing:
            db.add(Category(slug=c["slug"], name=c["name"], icon=c.get("icon", ""),
                            sort_order=c.get("sort_order", (i + 1) * 10)))
    db.commit()


def active_categories(db: Session) -> list[Category]:
    return list(db.scalars(select(Category).where(Category.active)
                           .order_by(Category.sort_order, Category.name)))


# ---------- availability & search ----------

def _on_loan():
    return exists().where(Loan.item_id == Item.id, Loan.status.in_(ACTIVE_LOAN_STATES))


def available_items_query():
    """Items anyone may see: listed, not removed, owner in good standing, not out on loan."""
    return (select(Item).join(User, Item.owner_id == User.id)
            .where(Item.active, ~Item.removed, User.is_active, ~_on_loan()))


def search_items(db: Session, viewer: User, q: str = "", category_slug: str = "") -> list[Item]:
    stmt = available_items_query().where(Item.owner_id != viewer.id)
    if category_slug:
        stmt = stmt.join(Category).where(Category.slug == category_slug)
    for word in q.split()[:8]:
        pattern = f"%{word.lower()}%"
        stmt = stmt.where(or_(func.lower(Item.title).like(pattern),
                              func.lower(Item.description).like(pattern)))
    return list(db.scalars(stmt.order_by(Item.created_at.desc()).limit(200)))


def is_available(db: Session, item: Item) -> bool:
    return db.scalar(available_items_query().where(Item.id == item.id)) is not None


def active_loan(db: Session, item: Item) -> Loan | None:
    return db.scalar(select(Loan).where(Loan.item_id == item.id,
                                        Loan.status.in_(ACTIVE_LOAN_STATES)))


# ---------- loan lifecycle ----------

def request_loan(db: Session, item: Item, borrower: User, loan_days: int, message: str) -> Loan:
    s = get_settings()
    if item.owner_id == borrower.id:
        raise LoanError("You can't borrow your own item.")
    if not is_available(db, item):
        raise LoanError("Sorry, that item isn't available right now.")
    if db.scalar(select(Loan).where(Loan.item_id == item.id, Loan.borrower_id == borrower.id,
                                    Loan.status == LoanStatus.requested)):
        raise LoanError("You've already asked to borrow this item.")
    if not 1 <= loan_days <= s.max_loan_days:
        raise LoanError(f"Please choose between 1 and {s.max_loan_days} days.")
    loan = Loan(item=item, borrower=borrower, loan_days=loan_days, message=message.strip()[:1000])
    db.add(loan)
    db.commit()
    return loan


def approve_loan(db: Session, loan: Loan, owner: User, loan_days: int | None = None) -> list[Loan]:
    """Approve one request; any other pending requests for the item are declined.
    Returns the declined loans so their borrowers can be told."""
    _require_owner(loan, owner)
    _require_status(loan, LoanStatus.requested)
    if active_loan(db, loan.item):
        raise LoanError("This item is already lent out.")
    if loan_days is not None:
        if not 1 <= loan_days <= get_settings().max_loan_days:
            raise LoanError("Please choose a valid loan length.")
        loan.loan_days = loan_days
    loan.status, loan.decided_at = LoanStatus.approved, now()
    others = list(db.scalars(select(Loan).where(Loan.item_id == loan.item_id, Loan.id != loan.id,
                                                Loan.status == LoanStatus.requested)))
    for o in others:
        o.status, o.decided_at = LoanStatus.declined, now()
    db.commit()
    return others


def decline_loan(db: Session, loan: Loan, owner: User) -> None:
    _require_owner(loan, owner)
    _require_status(loan, LoanStatus.requested)
    loan.status, loan.decided_at = LoanStatus.declined, now()
    db.commit()


def cancel_loan(db: Session, loan: Loan, user: User) -> None:
    """Borrower withdraws a request, or either party calls off an approved loan before pickup."""
    if user.id not in (loan.borrower_id, loan.item.owner_id):
        raise LoanError("That isn't your loan.")
    _require_status(loan, LoanStatus.requested, LoanStatus.approved)
    if loan.status == LoanStatus.requested and user.id != loan.borrower_id:
        raise LoanError("Use Decline to turn down a request.")
    loan.status, loan.decided_at = LoanStatus.cancelled, now()
    db.commit()


def record_pickup(db: Session, loan: Loan, borrower: User, condition: int, notes: str) -> None:
    if loan.borrower_id != borrower.id:
        raise LoanError("Only the borrower can confirm pickup.")
    _require_status(loan, LoanStatus.approved)
    _check_rating(condition)
    t = now()
    loan.status, loan.picked_up_at = LoanStatus.picked_up, t
    loan.due_at = t + timedelta(days=loan.loan_days)
    loan.pickup_condition, loan.pickup_notes = condition, notes.strip()[:1000]
    db.commit()


def record_return(db: Session, loan: Loan, owner: User, condition: int, notes: str) -> list[Flag]:
    _require_owner(loan, owner)
    _require_status(loan, LoanStatus.picked_up)
    _check_rating(condition)
    loan.status, loan.returned_at = LoanStatus.returned, now()
    loan.return_condition, loan.return_notes = condition, notes.strip()[:1000]
    loan.item.condition = condition
    flags = condition_flags(loan)
    db.add_all(flags)
    db.commit()
    return flags


def condition_flags(loan: Loan) -> list[Flag]:
    s = get_settings()
    flags = []
    before, after = loan.pickup_condition, loan.return_condition
    if before is not None and after is not None and before - after >= s.flag_condition_drop:
        flags.append(Flag(user_id=loan.borrower_id, loan_id=loan.id, reason=FlagReason.condition_drop,
                          details=f"Picked up at {before}/5, returned at {after}/5."))
    elif after is not None and after <= s.flag_condition_floor:
        flags.append(Flag(user_id=loan.borrower_id, loan_id=loan.id, reason=FlagReason.poor_condition,
                          details=f"Returned at {after}/5."))
    return flags


def _require_owner(loan: Loan, owner: User) -> None:
    if loan.item.owner_id != owner.id:
        raise LoanError("Only the owner can do that.")


def _require_status(loan: Loan, *allowed: LoanStatus) -> None:
    if loan.status not in allowed:
        raise LoanError("That loan can't be changed that way right now.")


def _check_rating(r: int) -> None:
    if not 1 <= r <= 5:
        raise LoanError("Please choose a rating from 1 to 5.")


# ---------- overdue (run daily from cron) ----------

def overdue_sweep(db: Session) -> dict:
    """Remind borrowers a day before the due date, and flag loans past the grace period.
    Returns {'remind': [loans], 'overdue': [loans]} for the caller to notify."""
    s, t = get_settings(), now()
    out = {"remind": [], "overdue": []}
    loans = db.scalars(select(Loan).where(Loan.status == LoanStatus.picked_up))
    for loan in loans:
        if not loan.reminder_sent and loan.due_at - t <= timedelta(days=1):
            loan.reminder_sent = True
            out["remind"].append(loan)
        if not loan.overdue_flagged and t > loan.due_at + timedelta(days=s.overdue_grace_days):
            loan.overdue_flagged = True
            db.add(Flag(user_id=loan.borrower_id, loan_id=loan.id, reason=FlagReason.overdue,
                        details=f"Due {loan.due_at:%b %d, %Y}; not returned."))
            out["overdue"].append(loan)
    db.commit()
    return out


# ---------- reputation ----------

def borrower_record(db: Session, user: User) -> dict:
    """What an owner sees before approving: a summary, never the details of others' complaints."""
    completed = db.scalar(select(func.count()).select_from(Loan).where(
        Loan.borrower_id == user.id, Loan.status == LoanStatus.returned)) or 0
    open_flags = db.scalar(select(func.count()).select_from(Flag).where(
        Flag.user_id == user.id, Flag.resolved_at.is_(None))) or 0
    return {"completed": completed, "open_flags": open_flags}
