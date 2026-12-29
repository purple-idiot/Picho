"""PH-08 static publisher: validates and extracts archives; never executes customer code."""
from __future__ import annotations

import hashlib
import fcntl
import os
import re
import shutil
import stat
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row

MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
MAX_UNPACKED_BYTES = 500 * 1024 * 1024
MAX_FILES = 10_000
MAX_FILE_BYTES = 100 * 1024 * 1024
_STORAGE_KEY = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.zip$")
_RESERVED = {".git", ".env", ".htaccess", ".htpasswd", ".picho"}


def _connect():
    return psycopg.connect(
        host=os.getenv("PGHOST", "127.0.0.1"),
        port=int(os.getenv("PGPORT", "5432")),
        dbname=os.getenv("PGDATABASE", "picho"),
        user=os.getenv("PGUSER", "picho"),
        password=os.getenv("PGPASSWORD", ""),
        connect_timeout=3,
        row_factory=dict_row,
    )


def _safe_member(raw_name: str) -> tuple[str, bool]:
    name = raw_name.replace(chr(92), "/")
    is_dir = name.endswith("/")
    if not name or name.startswith("/") or re.match(r"^[A-Za-z]:", name) or "\x00" in name:
        raise ValueError("unsafe_archive_path")
    parts = name.rstrip("/").split("/")
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise ValueError("unsafe_archive_path")
    if any(part.lower() in _RESERVED or part.lower().startswith((".env", ".git")) or part.lower() in {".ssh", ".aws", ".npmrc", ".netrc"} for part in parts):
        raise ValueError("reserved_archive_path")
    normalized = str(PurePosixPath(*parts))
    return normalized, is_dir


def _archive_entries(archive: zipfile.ZipFile):
    entries = archive.infolist()
    if not entries or len(entries) > MAX_FILES:
        raise ValueError("archive_file_count_out_of_range")
    seen: dict[str, bool] = {}
    normalized_entries = []
    total_declared = 0
    for entry in entries:
        normalized, is_dir = _safe_member(entry.filename)
        key = normalized.casefold()
        if key in seen:
            raise ValueError("duplicate_archive_path")
        seen[key] = is_dir
        mode = (entry.external_attr >> 16) & 0xFFFF
        kind = stat.S_IFMT(mode)
        if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise ValueError("archive_special_file_not_supported")
        if kind == stat.S_IFDIR and not is_dir:
            raise ValueError("archive_entry_type_mismatch")
        if kind == stat.S_IFREG and is_dir:
            raise ValueError("archive_entry_type_mismatch")
        if entry.flag_bits & 0x1:
            raise ValueError("encrypted_archives_not_supported")
        if entry.file_size > MAX_FILE_BYTES:
            raise ValueError("archive_file_too_large")
        total_declared += entry.file_size
        if total_declared > MAX_UNPACKED_BYTES:
            raise ValueError("archive_unpacked_size_too_large")
        normalized_entries.append((entry, normalized, is_dir))
    for _, normalized, is_dir in normalized_entries:
        parts = normalized.split("/")
        for index in range(1, len(parts)):
            parent = "/".join(parts[:index]).casefold()
            if parent in seen and not seen[parent]:
                raise ValueError("archive_path_type_collision")
        if not is_dir:
            prefix = normalized.casefold() + "/"
            if any(path.startswith(prefix) for path in seen):
                raise ValueError("archive_path_type_collision")
    yield from normalized_entries


def _extract_release_unlocked(storage_key: str, tenant_id: str, site_id: str, release_id: str, expected_sha256: str) -> Path:
    if not _STORAGE_KEY.fullmatch(storage_key):
        raise ValueError("invalid_storage_key")
    artifact_root = Path(os.getenv("PICHO_ARTIFACT_ROOT", "/var/lib/picho/artifacts")).resolve()
    site_root = Path(os.getenv("PICHO_SITE_ROOT", "/var/lib/picho/sites")).resolve()
    archive_path = (artifact_root / storage_key).resolve()
    if archive_path.parent != artifact_root or not archive_path.is_file():
        raise ValueError("release_archive_missing")
    if archive_path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise ValueError("archive_size_out_of_range")
    with archive_path.open("rb") as archive_stream:
        digest = hashlib.file_digest(archive_stream, "sha256").hexdigest()
    if digest != expected_sha256:
        raise ValueError("release_archive_integrity_mismatch")

    tenant = str(UUID(tenant_id))
    site = str(UUID(site_id))
    release = str(UUID(release_id))
    destination_parent = site_root / tenant / site
    destination_parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    final_dir = destination_parent / release
    temp_dir = destination_parent / (release + ".tmp-" + str(uuid4()))
    total_written = 0
    file_count = 0
    try:
        with zipfile.ZipFile(archive_path) as archive:
            members = list(_archive_entries(archive))
            for entry, normalized, is_dir in members:
                target = temp_dir.joinpath(*PurePosixPath(normalized).parts)
                resolved_parent = target.parent.resolve()
                if not resolved_parent.is_relative_to(temp_dir.resolve()):
                    raise ValueError("unsafe_archive_path")
                if is_dir:
                    target.mkdir(parents=True, exist_ok=True, mode=0o755)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
                file_written = 0
                with archive.open(entry, "r") as source, target.open("xb") as output:
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        file_written += len(chunk)
                        total_written += len(chunk)
                        if file_written > MAX_FILE_BYTES or total_written > MAX_UNPACKED_BYTES:
                            raise ValueError("archive_unpacked_size_too_large")
                        output.write(chunk)
                target.chmod(0o644)
                file_count += 1
            if file_count == 0 or total_written == 0:
                raise ValueError("archive_has_no_site_content")
        for directory, _, _ in os.walk(temp_dir, topdown=False):
            Path(directory).chmod(0o755)
        if final_dir.exists():
            shutil.rmtree(final_dir)
        os.replace(temp_dir, final_dir)
        return final_dir
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


def extract_release(storage_key: str, tenant_id: str, site_id: str, release_id: str, expected_sha256: str) -> Path:
    tenant = str(UUID(tenant_id))
    site = str(UUID(site_id))
    release = str(UUID(release_id))
    site_root = Path(os.getenv("PICHO_SITE_ROOT", "/var/lib/picho/sites")).resolve()
    parent = site_root / tenant / site
    parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    lock_path = parent / (release + ".lock")
    with lock_path.open("a+b") as lock_stream:
        fcntl.flock(lock_stream.fileno(), fcntl.LOCK_EX)
        try:
            return _extract_release_unlocked(storage_key, tenant, site, release, expected_sha256)
        finally:
            fcntl.flock(lock_stream.fileno(), fcntl.LOCK_UN)


def enqueue_publication(tenant_id: str, site_id: UUID, release_id: UUID) -> dict[str, Any] | None:
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""SELECT id,status FROM picho_sites
                WHERE tenant_id=%s AND id=%s FOR UPDATE""", (tenant_id, str(site_id)))
            site = cursor.fetchone()
            if site is None:
                return None
            cursor.execute("""SELECT id,publish_status,tenant_id,site_id
                FROM picho_site_releases
                WHERE id=%s AND site_id=%s AND tenant_id=%s""",
                (str(release_id), str(site_id), tenant_id))
            release = cursor.fetchone()
            if release is None:
                return None
            # The customer publish action is also the desired-release selection.
            # Serialize it with explicit selection and worker completion.
            cursor.execute("""UPDATE picho_sites SET selected_release_id=%s
                WHERE id=%s AND tenant_id=%s""", (str(release_id), str(site_id), tenant_id))
            if release["publish_status"] == "published":
                # A previously published release may become live again only if it
                # is still the customer's selected release and the site is active.
                cursor.execute("""UPDATE picho_sites SET published_release_id=%s,status='active'
                    WHERE id=%s AND tenant_id=%s AND selected_release_id=%s
                      AND status IN ('created','pending','active')""",
                    (str(release_id), str(site_id), tenant_id, str(release_id)))
                return {"release_id": str(release_id), "status": "published",
                        "activated": cursor.rowcount == 1}
            cursor.execute("""SELECT id,status FROM picho_publication_jobs WHERE release_id=%s""",
                (str(release_id),))
            existing_job = cursor.fetchone()
            if existing_job and existing_job["status"] in {"queued", "processing"}:
                return {"release_id": str(release_id), "status": existing_job["status"], "activated": False}
            if existing_job:
                cursor.execute("""UPDATE picho_publication_jobs SET status='queued',attempts=0,
                    lease_expires_at=NULL,error_code=NULL,updated_at=NOW() WHERE id=%s""",
                    (str(existing_job["id"]),))
            else:
                cursor.execute("""INSERT INTO picho_publication_jobs
                    (id,tenant_id,site_id,release_id,status,attempts,lease_expires_at,error_code)
                    VALUES (%s,%s,%s,%s,'queued',0,NULL,NULL)""",
                    (str(uuid4()), tenant_id, str(site_id), str(release_id)))
            cursor.execute("""UPDATE picho_site_releases SET publish_status='queued',publish_error_code=NULL
                WHERE id=%s AND tenant_id=%s""", (str(release_id), tenant_id))
            return {"release_id": str(release_id), "status": "queued", "activated": False}


def rollback_release(tenant_id: str, site_id: UUID, release_id: UUID, actor: str) -> dict[str, Any] | None:
    """Atomically select and restore a published release without bypassing suspension."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            # Match the site-first lock order used by enqueue, selection and worker
            # completion. This serializes rollback against publication transitions.
            cursor.execute("""SELECT id,status FROM picho_sites
                WHERE id=%s AND tenant_id=%s FOR UPDATE""", (str(site_id), tenant_id))
            site = cursor.fetchone()
            if site is None:
                return None
            if site["status"] not in {"active", "suspended"}:
                raise ValueError("site_not_published")
            cursor.execute("""SELECT r.id,r.publish_status FROM picho_site_releases r
                WHERE r.id=%s AND r.site_id=%s AND r.tenant_id=%s""",
                (str(release_id), str(site_id), tenant_id))
            release = cursor.fetchone()
            if release is None:
                return None
            if release["publish_status"] != "published":
                raise ValueError("release_not_published")
            cursor.execute("""UPDATE picho_site_releases SET status='archived'
                WHERE tenant_id=%s AND site_id=%s AND status='selected'""",
                (tenant_id, str(site_id)))
            cursor.execute("""UPDATE picho_site_releases SET status='selected'
                WHERE tenant_id=%s AND site_id=%s AND id=%s""",
                (tenant_id, str(site_id), str(release_id)))
            cursor.execute("""UPDATE picho_sites SET selected_release_id=%s,published_release_id=%s
                WHERE id=%s AND tenant_id=%s""",
                (str(release_id), str(release_id), str(site_id), tenant_id))
            cursor.execute("""INSERT INTO picho_site_audit
                (site_id,tenant_id,action,actor,details)
                VALUES (%s,%s,'release_rolled_back',%s,jsonb_build_object('release_id',%s::text))""",
                (str(site_id), tenant_id, actor, str(release_id)))
            return {"release_id": str(release_id), "status": "published", "rolled_back": True,
                    "site_status": site["status"]}



def publication_status(tenant_id: str, site_id: UUID) -> list[dict[str, Any]]:
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""SELECT r.id,r.original_filename,r.publish_status,r.publish_error_code,
                r.published_at,r.created_at,(s.published_release_id=r.id) AS is_live
                FROM picho_site_releases r JOIN picho_sites s ON s.id=r.site_id
                WHERE r.tenant_id=%s AND r.site_id=%s ORDER BY r.created_at DESC""",
                (tenant_id, str(site_id)))
            return list(cursor.fetchall())


def claim_publication(worker_id: str = "picho-static-publisher", lease_seconds: int = 600) -> dict[str, Any] | None:
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""WITH exhausted AS (
                    UPDATE picho_publication_jobs SET status='failed',error_code='publisher_attempts_exhausted',
                        lease_expires_at=NULL,lease_token=NULL,updated_at=NOW()
                    WHERE status='processing' AND lease_expires_at < NOW() AND attempts >= 3
                    RETURNING release_id,tenant_id
                )
                UPDATE picho_site_releases r SET publish_status='failed',
                    publish_error_code='publisher_attempts_exhausted'
                FROM exhausted e WHERE r.id=e.release_id AND r.tenant_id=e.tenant_id""")
            cursor.execute("""SELECT id,tenant_id,site_id,release_id,attempts
                FROM picho_publication_jobs
                WHERE (status='queued' OR (status='processing' AND lease_expires_at < NOW()))
                  AND attempts < 3
                ORDER BY created_at ASC LIMIT 1 FOR UPDATE SKIP LOCKED""")
            job = cursor.fetchone()
            if job is None:
                return None
            lease_token = str(uuid4())
            cursor.execute("""UPDATE picho_publication_jobs SET status='processing',
                attempts=attempts+1,lease_expires_at=NOW()+(%s * INTERVAL '1 second'),
                lease_token=%s,updated_at=NOW() WHERE id=%s""",
                (lease_seconds, lease_token, str(job["id"])))
            cursor.execute("""UPDATE picho_site_releases SET publish_status='processing'
                WHERE id=%s AND tenant_id=%s""", (str(job["release_id"]), str(job["tenant_id"])))
            cursor.execute("""SELECT j.id,j.tenant_id,j.site_id,j.release_id,j.attempts,j.lease_token,
                r.storage_key,r.sha256 FROM picho_publication_jobs j
                JOIN picho_site_releases r ON r.id=j.release_id WHERE j.id=%s""",
                (str(job["id"]),))
            return cursor.fetchone()


def complete_publication(job: dict[str, Any]) -> None:
    with _connect() as connection:
        with connection.cursor() as cursor:
            # Keep the parent-site lock first across all publication transitions.
            # Rollback and enqueue use this same order, avoiding release/site lock
            # inversions and ensuring a rollback wins over late worker completion.
            cursor.execute("""SELECT id FROM picho_sites
                WHERE id=%s AND tenant_id=%s FOR UPDATE""",
                (str(job["site_id"]), str(job["tenant_id"])))
            if cursor.fetchone() is None:
                return
            cursor.execute("""UPDATE picho_publication_jobs SET status='published',
                lease_expires_at=NULL,lease_token=NULL,error_code=NULL,updated_at=NOW()
                WHERE id=%s AND lease_token=%s AND status='processing'""",
                (str(job["id"]), str(job["lease_token"])))
            if cursor.rowcount != 1:
                return
            cursor.execute("""UPDATE picho_site_releases SET publish_status='published',
                published_at=NOW(),publish_error_code=NULL WHERE id=%s AND tenant_id=%s""",
                (str(job["release_id"]), str(job["tenant_id"])))
            # A late worker must not replace a newer selected release. The
            # predicate is checked atomically with the pointer update so a
            # concurrent selection wins regardless of worker completion order.
            # First publication activates a new site, but an in-flight job
            # must never reactivate a suspended site or replace a newer selection.
            cursor.execute("""UPDATE picho_sites SET published_release_id=%s,status='active'
                WHERE id=%s AND tenant_id=%s AND selected_release_id=%s
                  AND status IN ('created','pending','active')""",
                (str(job["release_id"]), str(job["site_id"]), str(job["tenant_id"]),
                 str(job["release_id"])))
            if cursor.rowcount == 1:
                # A domain can be connected before its first release is live.
                # Complete the verified NS-to-site mapping now that this exact
                # selected release is published. Repeated publication is safe;
                # existing hostname mappings are never reassigned or overwritten.
                cursor.execute("""SELECT id,hostname FROM picho_domain_connections
                    WHERE tenant_id=%s AND site_id=%s
                      AND connection_type IN ('ns','txt') AND status='active'
                    ORDER BY created_at""",
                    (str(job["tenant_id"]), str(job["site_id"])))
                for domain in cursor.fetchall():
                    cursor.execute("""INSERT INTO picho_domains
                        (id,tenant_id,site_id,hostname,verification_token,status,verified_at)
                        SELECT %s,%s,%s,%s,%s,'verified',NOW()
                        FROM picho_sites s
                        WHERE s.id=%s AND s.tenant_id=%s AND s.status='active'
                          AND s.published_release_id=%s
                        ON CONFLICT(hostname) DO UPDATE
                        SET status='verified',verified_at=COALESCE(picho_domains.verified_at,EXCLUDED.verified_at)
                        WHERE picho_domains.tenant_id=EXCLUDED.tenant_id
                          AND picho_domains.site_id=EXCLUDED.site_id
                          AND picho_domains.status='pending'""",
                        (str(uuid4()), str(job["tenant_id"]), str(job["site_id"]),
                         domain["hostname"],
                         "picho-ns-verified:" + str(domain["id"]),
                         str(job["site_id"]), str(job["tenant_id"]),
                         str(job["release_id"])))


def fail_publication(job: dict[str, Any], error_code: str) -> None:
    retry = int(job["attempts"]) < 3
    next_status = "queued" if retry else "failed"
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""UPDATE picho_publication_jobs SET status=%s,lease_expires_at=NULL,
                lease_token=NULL,error_code=%s,updated_at=NOW()
                WHERE id=%s AND lease_token=%s AND status='processing'""",
                (next_status, error_code[:64], str(job["id"]), str(job["lease_token"])))
            if cursor.rowcount != 1:
                return
            cursor.execute("""UPDATE picho_site_releases SET publish_status=%s,publish_error_code=%s
                WHERE id=%s AND tenant_id=%s""",
                ("queued" if retry else "failed", error_code[:64], str(job["release_id"]), str(job["tenant_id"])))


def run_worker(poll_seconds: float = 2.0) -> None:
    while True:
        job = claim_publication()
        if job is None:
            time.sleep(poll_seconds)
            continue
        try:
            extract_release(job["storage_key"], str(job["tenant_id"]), str(job["site_id"]),
                            str(job["release_id"]), job["sha256"])
            complete_publication(job)
        except ValueError as exc:
            fail_publication(job, str(exc).split(":", 1)[0].replace("-", "_"))
        except (OSError, zipfile.BadZipFile, psycopg.Error):
            fail_publication(job, "publisher_runtime_error")


if __name__ == "__main__":
    run_worker()
