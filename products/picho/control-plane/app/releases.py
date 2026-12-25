"""Immutable ZIP release archive registry; no archive is executed or published here."""
from __future__ import annotations
import hashlib
import os
import zipfile
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4
from io import BytesIO

import psycopg
from psycopg.rows import dict_row

from app.publishing import MAX_ARCHIVE_BYTES, _archive_entries


def _connect():
    return psycopg.connect(host=os.getenv("PGHOST","127.0.0.1"),port=int(os.getenv("PGPORT","5432")),
        dbname=os.getenv("PGDATABASE","picho"),user=os.getenv("PGUSER","picho"),
        password=os.getenv("PGPASSWORD",""),connect_timeout=3,row_factory=dict_row)


def validate_archive(data: bytes) -> None:
    """Apply the same archive policy at upload and publication boundaries."""
    if not data or len(data) > MAX_ARCHIVE_BYTES:
        raise ValueError("archive_size_out_of_range")
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            # Keep upload acceptance identical to the publisher's extraction policy:
            # normalized paths, duplicate/case collisions, special files, reserved
            # paths, encrypted entries and expansion limits are checked centrally.
            list(_archive_entries(archive))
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
            # Lock the parent site before touching release rows. Publication
            # enqueue uses the same lock order, preventing cross-operation
            # deadlocks while selection and publish requests race.
            cursor.execute("""SELECT id FROM picho_sites
                WHERE tenant_id=%s AND id=%s FOR UPDATE""", (tenant_id, str(site_id)))
            if cursor.fetchone() is None:
                return None
            cursor.execute("""SELECT id FROM picho_site_releases
                WHERE tenant_id=%s AND site_id=%s AND id=%s""",
                (tenant_id, str(site_id), str(release_id)))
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
