"""Apply versioned PostgreSQL migrations in a transaction per file."""
import os
from pathlib import Path
import psycopg

MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "migrations"

def connection_settings():
    return {"host":os.getenv("PGHOST","127.0.0.1"),"port":int(os.getenv("PGPORT","5432")),
            "dbname":os.getenv("PGDATABASE","picho"),"user":os.getenv("PGUSER","picho"),
            "password":os.getenv("PGPASSWORD",""),"connect_timeout":5}

def apply_migrations():
    applied = []
    with psycopg.connect(**connection_settings()) as connection:
        connection.execute("CREATE SCHEMA IF NOT EXISTS picho")
        connection.execute("""CREATE TABLE IF NOT EXISTS picho.schema_migrations (
            version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())""")
        for migration in sorted(MIGRATIONS_DIR.glob("[0-9]*.sql")):
            version = migration.stem
            exists = connection.execute("SELECT 1 FROM picho.schema_migrations WHERE version=%s",(version,)).fetchone()
            if exists:
                continue
            connection.execute(migration.read_text(encoding="utf-8"))
            connection.execute("INSERT INTO picho.schema_migrations(version) VALUES(%s)",(version,))
            applied.append(version)
    return applied

if __name__ == "__main__":
    print(f"Picho migrations complete; newly applied: {apply_migrations()}")
