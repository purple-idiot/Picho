"""Create the first Picho platform administrator interactively."""
import getpass
import re
import sys

import psycopg

from app.migrate import connection_settings
from app.security import hash_password


EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def bootstrap_admin() -> None:
    email = input("Platform admin email: ").strip().lower()
    display_name = input("Display name: ").strip()
    if not EMAIL_PATTERN.fullmatch(email) or len(email) > 320:
        raise ValueError("A valid email address is required.")
    if not 1 <= len(display_name) <= 160:
        raise ValueError("Display name must contain 1 to 160 characters.")

    password = getpass.getpass("Password (12-128 characters): ")
    confirmation = getpass.getpass("Confirm password: ")
    if password != confirmation:
        raise ValueError("Passwords do not match.")
    encoded = hash_password(password)

    with psycopg.connect(**connection_settings()) as connection:
        exists = connection.execute(
            "SELECT 1 FROM picho.users WHERE email = %s", (email,)
        ).fetchone()
        if exists:
            raise ValueError("That account already exists; refusing to overwrite it.")
        connection.execute(
            """INSERT INTO picho.users (email, password_hash, display_name, is_platform_admin)
               VALUES (%s, %s, %s, TRUE)""",
            (email, encoded, display_name),
        )
    print(f"Created Picho platform administrator: {email}")


if __name__ == "__main__":
    try:
        bootstrap_admin()
    except (ValueError, psycopg.Error) as exc:
        print(f"Bootstrap failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
