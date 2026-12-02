"""Seed staff users for end-to-end tests (CI / local only).

    printf '%s' "$E2E_ADMIN_PASSWORD" | python -m backend.scripts.seed_e2e_staff

Creates (or resets the password of) `e2e-admin@example.com`. Refuses to run
in production: real admins are created only with create_admin (prompt).
"""

import asyncio
import sys

from backend.auth.staff_auth import hash_password
from backend.config import get_settings
from backend.db import staff_repository
from backend.db.connection import AsyncSessionLocal, engine
from backend.db.models import StaffRole

E2E_ADMIN_EMAIL = "e2e-admin@example.com"


async def seed(password: str) -> None:
    async with AsyncSessionLocal() as db:
        user = await staff_repository.get_staff_user_by_email(db, E2E_ADMIN_EMAIL)
        if user is None:
            await staff_repository.create_staff_user(
                db, E2E_ADMIN_EMAIL, "E2E Admin", hash_password(password), StaffRole.ADMIN
            )
        else:
            await staff_repository.set_password_hash(db, user.id, hash_password(password))
    await engine.dispose()


def main() -> int:
    settings = get_settings()
    if settings.is_production:
        print("Refusing to seed E2E staff in production.", file=sys.stderr)
        return 1
    # From stdin (CLAUDE.md: only config.py reads the environment).
    password = sys.stdin.readline().strip()
    if len(password) < 10:
        print("Pipe the password (min 10 characters) on stdin.", file=sys.stderr)
        return 1
    asyncio.run(seed(password))
    print(f"Seeded {E2E_ADMIN_EMAIL}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
