"""Operator commands.

    uv run python -m app.cli bootstrap --email admin@example.gov.in --name "..." \
        --org-name "..." --org-slug ...

Creates the first organization and a platform administrator. This is the only way to
create an account without an invitation. The password is read from the
JALNIVA_BOOTSTRAP_PASSWORD environment variable or prompted for; it is never an argument.
"""

import argparse
import getpass
import os
import sys

from email_validator import EmailNotValidError, validate_email
from sqlalchemy import select

from app.core.security import hash_password, password_problems
from app.db.session import _session_factory
from app.models.auth import Membership, Organization, Role, User
from app.services import audit


def bootstrap(args: argparse.Namespace) -> int:
    try:
        # Same rules as invitations (rejects reserved domains such as .local or .test).
        email = validate_email(args.email.strip(), check_deliverability=False).normalized.lower()
    except EmailNotValidError as exc:
        print(f"Invalid email: {exc}", file=sys.stderr)
        return 2
    password = os.environ.get("JALNIVA_BOOTSTRAP_PASSWORD") or getpass.getpass("Password: ")
    problems = password_problems(password, email)
    if problems:
        print("Password " + "; ".join(problems), file=sys.stderr)
        return 2

    with _session_factory()() as db:
        if db.scalar(select(User.id).where(User.email == email)):
            print(f"User {email} already exists", file=sys.stderr)
            return 1
        org = db.scalar(select(Organization).where(Organization.slug == args.org_slug))
        if org is None:
            org = Organization(name=args.org_name, slug=args.org_slug, district=args.district)
            db.add(org)
            db.flush()
        user = User(email=email, full_name=args.name, password_hash=hash_password(password),
                    is_platform_admin=True)
        db.add(user)
        db.flush()
        db.add(Membership(user_id=user.id, organization_id=org.id, role=Role.ADMINISTRATOR))
        audit.record(db, "platform.bootstrap", actor=user, entity_type="user",
                     entity_id=user.id, organization_id=org.id)
        db.commit()
        print(f"Created platform administrator {email} in organization '{org.name}' ({org.id})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jalniva")
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("bootstrap", help="create the first organization and platform admin")
    b.add_argument("--email", required=True)
    b.add_argument("--name", required=True)
    b.add_argument("--org-name", required=True)
    b.add_argument("--org-slug", required=True)
    b.add_argument("--district", default="Kanniyakumari")
    b.set_defaults(func=bootstrap)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
