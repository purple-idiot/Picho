"""Immutable ZIP release archive registry; no archive is executed or published here."""
from __future__ import annotations
import hashlib
import os
import re
import zipfile
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4
from io import BytesIO

import psycopg
from psycopg.rows import dict_row

MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
MAX_UNPACKED_BYTES = 500 * 1024 * 1024
MAX_ARCHIVE_FILES = 10_000
_SAFE_NAME = re.compile(r"^[^/\\\\]+$")


def _connect():
    return psycopg.connect(host=os.getenv("PGHOST","127.0.0.1"),port=int(os.getenv("PGPORT","5432")),
        dbname=os.getenv("PGDATABASE","picho"),user=os.getenv("PGUSER","picho"),
        password=os.getenv("PGPASSWORD",""),connect_timeout=3,row_factory=dict_row)


def validate_archive(data: bytes) -> None:
    if not data or len(data) > MAX_ARCHIVE_BYTES:
        raise ValueError("archive_size_out_of_range")
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            if not entries or len(entries) > MAX_ARCHIVE_FILES:
                raise ValueError("archive_file_count_out_of_range")
            total = 0
            for entry in entries:
                name = entry.filename.replace(chr(92), "/")
                parts = name.split("/")
                if name.startswith("/") or re.match(r"^[A-Za-z]:", name) or "\x00" in name or any(part in {"..", ""} for part in parts[:-1]):
                    raise ValueError("unsafe_archive_path")
                if entry.flag_bits & 0x1:
                    raise ValueError("encrypted_archives_not_supported")
                mode = (entry.external_attr >> 16) & 0xFFFF
                if (mode & 0o170000) == 0o120000:
                    raise ValueError("archive_symlinks_not_supported")
                total += entry.file_size
                if total > MAX_UNPACKED_BYTES:
                    raise ValueError("archive_unpacked_size_too_large")
            bad = archive.testzip()
            if bad:
                raise ValueError("corrupt_archive")
    except zipfile.BadZipFile as exc:
        raise ValueError("invalid_zip_archive") from exc


def store_release(tenant_id: str, site_id: UUID, filename: str, data: bytes) -> dict[str, Any]:
    validate_archive(data)
    digest = hashlib.sha256(data).hexdigest()
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT id,tenant_id,site_id,original_filename,sha256,size_bytes,status,created_at "
                           "FROM picho_site_releases WHERE tenant_id=%s AND site_id=%s AND sha256=%s",
                           (tenant_id,str(site_id),digest))
            existing = cursor.fetchone()
            if existing:
                return existing
            cursor.execute("SELECT id FROM picho_sites WHERE tenant_id=%s AND id=%s",(tenant_id,str(site_id)))
            if cursor.fetchone() is None:
                raise LookupError("site_not_found")
    root = Path(os.getenv("PICHO_ARTIFACT_ROOT","/var/lib/picho/artifacts")).resolve()
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    os.chmod(root,0o700)
    release_id = str(uuid4())
    storage_key = release_id + ".zip"
    target = root / storage_key
    temporary = root / (release_id + ".tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary,target)
        os.chmod(target,0o600)
        with _connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("""INSERT INTO picho_site_releases
                    (id,tenant_id,site_id,original_filename,storage_key,sha256,size_bytes)
                    VALUES (%s,%s,%s,%s,%s,%s,%s)
                    RETURNING id,tenant_id,site_id,original_filename,sha256,size_bytes,status,created_at""",
                    (release_id,tenant_id,str(site_id),filename.replace(chr(92),"/").split("/")[-1],storage_key,digest,len(data)))
                return cursor.fetchone()
    except psycopg.errors.UniqueViolation:
        temporary.unlink(missing_ok=True)
        target.unlink(missing_ok=True)
        with _connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("""SELECT id,tenant_id,site_id,original_filename,sha256,size_bytes,status,created_at
                    FROM picho_site_releases WHERE tenant_id=%s AND site_id=%s AND sha256=%s""",
                    (tenant_id,str(site_id),digest))
                existing = cursor.fetchone()
                if existing:
                    return existing
        raise
    except Exception:
        temporary.unlink(missing_ok=True)
        target.unlink(missing_ok=True)
        raise


def list_releases(tenant_id: str, site_id: UUID) -> list[dict[str, Any]]:
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""SELECT id,site_id,original_filename,sha256,size_bytes,status,created_at
                FROM picho_site_releases WHERE tenant_id=%s AND site_id=%s ORDER BY created_at DESC""",
                (tenant_id,str(site_id),))
            return list(cursor.fetchall())


def select_release(tenant_id: str, site_id: UUID, release_id: UUID) -> dict[str, Any] | None:
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""SELECT id FROM picho_site_releases
                WHERE tenant_id=%s AND site_id=%s AND id=%s""",(tenant_id,str(site_id),str(release_id)))
            if cursor.fetchone() is None:
                return None
            cursor.execute("""UPDATE picho_site_releases SET status='archived'
                WHERE tenant_id=%s AND site_id=%s AND status='selected'""",(tenant_id,str(site_id)))
            cursor.execute("""UPDATE picho_site_releases SET status='selected'
                WHERE tenant_id=%s AND site_id=%s AND id=%s""",(tenant_id,str(site_id),str(release_id)))
            cursor.execute("""UPDATE picho_sites SET selected_release_id=%s
                WHERE tenant_id=%s AND id=%s""",(str(release_id),tenant_id,str(site_id)))
            cursor.execute("""SELECT id,site_id,original_filename,sha256,size_bytes,status,created_at
                FROM picho_site_releases WHERE tenant_id=%s AND site_id=%s AND id=%s""",
                (tenant_id,str(site_id),str(release_id),))
            return cursor.fetchone()
