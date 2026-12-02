"""Create the first dashboard admin (spec 4.2).

    python -m backend.scripts.create_admin --email owner@example.com [--name "Owner"]

The password is read from an interactive prompt (twice) and is never
accepted as a command-line argument, so it cannot leak into shell history or
process listings. Exit codes: 0 created, 1 invalid input or the email is
already a staff user, 2 database error.
"""

import argparse
import asyncio
import getpass
import logging
import sys
from collections.abc import Callable

from email_validator import EmailNotValidError, validate_email
from sqlalchemy.exc import SQLAlchemyError

from backend.auth.staff_auth import WeakPasswordError, hash_password
from backend.db import staff_repository
from backend.db.connection import AsyncSessionLocal, engine
from backend.db.models import StaffRole

logger = logging.getLogger(__name__)

Prompt = Callable[[str], str]


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Create a dashboard admin user.")
    parser.add_argument("--email", required=True, help="Admin email address (used to sign in).")
    parser.add_argument("--name", default="", help="Display name (optional).")
    return parser.parse_args(argv)


def _read_password(prompt: Prompt) -> str:
    first = prompt("Password (min 10 characters): ")
    second = prompt("Repeat password: ")
    if first != second:
        raise WeakPasswordError("Passwords do not match.")
    return first


async def create_admin(email: str, name: str, password_hash: str) -> bool:
    """Returns False if a staff user with that email already exists."""
    async with AsyncSessionLocal() as db:
        if await staff_repository.get_staff_user_by_email(db, email) is not None:
            return False
        await staff_repository.create_staff_user(db, email, name, password_hash, StaffRole.ADMIN)
        return True


async def _run(email: str, name: str, password_hash: str) -> bool:
    try:
        return await create_admin(email, name, password_hash)
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None, prompt: Prompt = getpass.getpass) -> int:
    args = _parse_args(argv)
    try:
        email = validate_email(args.email, check_deliverability=False).normalized
    except EmailNotValidError:
        print("Error: that is not a valid email address.", file=sys.stderr)
        return 1
    try:
        password_hash = hash_password(_read_password(prompt))
    except WeakPasswordError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    try:
        created = asyncio.run(_run(email, args.name, password_hash))
    except (SQLAlchemyError, OSError) as exc:
        logger.error("create_admin_failed: %s", type(exc).__name__)
        print("Error: could not reach the database. Check DATABASE_URL and run migrations.", file=sys.stderr)
        return 2
    if not created:
        print("Error: a staff user with that email already exists.", file=sys.stderr)
        return 1
    print(f"Admin created: {email.lower()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
