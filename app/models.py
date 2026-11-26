import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from .db import Base


def now() -> datetime:
    return datetime.now(timezone.utc)


class UTCDateTime(TypeDecorator):
    """Stores UTC; always hands back timezone-aware datetimes (SQLite drops tzinfo)."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is not None and value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return value

    def process_result_value(self, value, dialect):
        if value is not None and value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value


def new_id() -> str:
    return uuid.uuid4().hex


class NotifyBy(str, enum.Enum):
    email = "email"
    sms = "sms"
    both = "both"


class LoanStatus(str, enum.Enum):
    requested = "requested"
    approved = "approved"
    declined = "declined"
    cancelled = "cancelled"
    picked_up = "picked_up"
    returned = "returned"


# Loans in these states make an item unavailable to everyone else.
ACTIVE_LOAN_STATES = (LoanStatus.approved, LoanStatus.picked_up)


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    phone: Mapped[str | None] = mapped_column(String(32))
    password_hash: Mapped[str] = mapped_column(String(255))
    street_address: Mapped[str] = mapped_column(String(255))  # private: shown only to an approved borrower
    address_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    notify_by: Mapped[NotifyBy] = mapped_column(Enum(NotifyBy), default=NotifyBy.email)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=now)

    items: Mapped[list["Item"]] = relationship(back_populates="owner")


class Category(Base):
    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(60), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    icon: Mapped[str] = mapped_column(String(16), default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Item(Base):
    __tablename__ = "items"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id"))
    title: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    condition: Mapped[int] = mapped_column(Integer, default=4)  # owner's own 1-5 rating
    photo: Mapped[str | None] = mapped_column(String(64))
    active: Mapped[bool] = mapped_column(Boolean, default=True)  # False = paused or removed
    removed: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=now)

    owner: Mapped[User] = relationship(back_populates="items")
    category: Mapped[Category] = relationship()
    loans: Mapped[list["Loan"]] = relationship(back_populates="item")


class Loan(Base):
    __tablename__ = "loans"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    item_id: Mapped[str] = mapped_column(ForeignKey("items.id"), index=True)
    borrower_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    status: Mapped[LoanStatus] = mapped_column(Enum(LoanStatus), default=LoanStatus.requested, index=True)
    loan_days: Mapped[int] = mapped_column(Integer, default=14)
    message: Mapped[str] = mapped_column(Text, default="")

    requested_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=now)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    picked_up_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    due_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    returned_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    reminder_sent: Mapped[bool] = mapped_column(Boolean, default=False)
    overdue_flagged: Mapped[bool] = mapped_column(Boolean, default=False)

    pickup_condition: Mapped[int | None] = mapped_column(Integer)
    pickup_notes: Mapped[str] = mapped_column(Text, default="")
    return_condition: Mapped[int | None] = mapped_column(Integer)
    return_notes: Mapped[str] = mapped_column(Text, default="")

    item: Mapped[Item] = relationship(back_populates="loans")
    borrower: Mapped[User] = relationship()


class FlagReason(str, enum.Enum):
    condition_drop = "condition_drop"
    poor_condition = "poor_condition"
    overdue = "overdue"
    manual = "manual"


class Flag(Base):
    __tablename__ = "flags"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    loan_id: Mapped[str | None] = mapped_column(ForeignKey("loans.id"))
    reason: Mapped[FlagReason] = mapped_column(Enum(FlagReason))
    details: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=now)
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    resolution: Mapped[str] = mapped_column(Text, default="")

    user: Mapped[User] = relationship()
    loan: Mapped[Loan | None] = relationship()
