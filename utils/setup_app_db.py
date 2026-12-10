"""
One-off setup for the app's own tables (run as the database OWNER from .env).

- Applies every SQL file in db/migrations in order (they are safe to re-run).
- Creates the `agent_writer` login if missing, with a random password that is
  appended to .env as writer_user / writer_password and never printed.
- agent_writer may only read/write tables in the `app` schema; the taxi data in
  `public` stays out of its reach.

Run:  uv run python -m utils.setup_app_db
      uv run python -m utils.setup_app_db --reset-password   (if .env lost writer_password)
"""
import os
import secrets
import sys
from pathlib import Path

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import psycopg2
from psycopg2 import sql

from utils.config import DB_CONFIG

ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS = ROOT / "db" / "migrations"
ENV_FILE = ROOT / ".env"
WRITER = "agent_writer"


def apply_migrations(cur) -> None:
    for path in sorted(MIGRATIONS.glob("*.sql")):
        cur.execute(path.read_text(encoding="utf-8"))
        print(f"Applied {path.name}")


def ensure_writer_role(cur, reset_password: bool = False) -> str | None:
    """Create agent_writer if missing. Returns the new password, or None if it already existed.
    With reset_password, an existing role gets a new password (use it if .env lost the old one)."""
    cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (WRITER,))
    if cur.fetchone():
        if not reset_password:
            print(f"Role {WRITER} already exists (password unchanged; use --reset-password if .env lost it)")
            return None
        password = secrets.token_urlsafe(24)
        cur.execute(sql.SQL("ALTER ROLE {} PASSWORD %s").format(sql.Identifier(WRITER)), (password,))
        print(f"Reset the password of role {WRITER}")
        return password
    password = secrets.token_urlsafe(24)
    cur.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD %s").format(sql.Identifier(WRITER)), (password,))
    print(f"Created role {WRITER}")
    return password


def grant_writer(cur) -> None:
    w = sql.Identifier(WRITER)
    cur.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(DB_CONFIG["database"]), w))
    cur.execute(sql.SQL("GRANT USAGE ON SCHEMA app TO {}").format(w))
    cur.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA app TO {}").format(w))
    cur.execute(sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA app TO {}").format(w))
    # Tables and sequences created later in `app` get the same rights automatically.
    cur.execute(sql.SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA app GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {}").format(w))
    cur.execute(sql.SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA app GRANT USAGE, SELECT ON SEQUENCES TO {}").format(w))
    print(f"Granted {WRITER} access to schema app only")


def save_password(password: str) -> None:
    text = ENV_FILE.read_text(encoding="utf-8") if ENV_FILE.exists() else ""
    lines = [l for l in text.splitlines() if not l.startswith(("writer_user=", "writer_password="))]
    lines += ["", "# Written by utils/setup_app_db.py - app tables only (schema app)",
              f"writer_user={WRITER}", f"writer_password={password}"]
    ENV_FILE.write_text("\n".join(lines).rstrip("\n") + "\n", encoding="utf-8")
    print("Saved writer_user / writer_password to .env (not shown)")


def main() -> None:
    conn = psycopg2.connect(**DB_CONFIG)
    try:
        with conn, conn.cursor() as cur:  # one transaction: all or nothing
            apply_migrations(cur)
            password = ensure_writer_role(cur, reset_password="--reset-password" in sys.argv)
            grant_writer(cur)
        if password:
            save_password(password)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
