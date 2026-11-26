"""Admin commands.

  python -m app.cli init-db
  python -m app.cli make-admin someone@example.com
  python -m app.cli daily          # reminders + overdue flags; run from cron once a day
"""

import sys

from sqlalchemy import select

from .db import SessionLocal
from .main import init_db
from .models import User
from .notify import notify
from .services import overdue_sweep


def daily() -> None:
    with SessionLocal() as db:
        result = overdue_sweep(db)
        for loan in result["remind"]:
            notify(loan.borrower, "a friendly reminder",
                   f"\"{loan.item.title}\" is due back to {loan.item.owner.name} on {loan.due_at:%A, %B %d}.")
        for loan in result["overdue"]:
            notify(loan.borrower, "please return a borrowed item",
                   f"\"{loan.item.title}\" was due back on {loan.due_at:%A, %B %d}. "
                   f"Please return it to {loan.item.owner.name} as soon as you can.")
            notify(loan.item.owner, "an item is overdue",
                   f"\"{loan.item.title}\" was due back on {loan.due_at:%B %d}. A volunteer has been alerted.")
            for admin in db.scalars(select(User).where(User.is_admin, User.is_active)):
                notify(admin, "overdue loan flagged",
                       f"{loan.borrower.name} has not returned \"{loan.item.title}\" to {loan.item.owner.name} "
                       f"(due {loan.due_at:%B %d}). See the Admin page.")
        print(f"reminders: {len(result['remind'])}, overdue: {len(result['overdue'])}")


def main(argv: list[str]) -> None:
    cmd = argv[0] if argv else ""
    if cmd == "init-db":
        init_db()
        print("database ready")
    elif cmd == "make-admin" and len(argv) == 2:
        init_db()
        with SessionLocal() as db:
            user = db.scalar(select(User).where(User.email == argv[1].lower()))
            if not user:
                sys.exit("No member with that email. They need to register first.")
            user.is_admin = True
            db.commit()
            print(f"{user.name} is now an admin")
    elif cmd == "daily":
        daily()
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
