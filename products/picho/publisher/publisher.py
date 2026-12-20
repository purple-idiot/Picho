"""Picho static-site publisher.

Publishes validated static ZIP files only. It never executes customer code.
"""
import hashlib
import os
import shutil
import socket
import tempfile
import time
import uuid
import zipfile
from pathlib import Path, PurePosixPath

import psycopg

ARTIFACT_ROOT = Path(os.getenv("PICHO_ARTIFACT_ROOT", "/var/lib/picho/artifacts"))
RELEASE_ROOT = Path(os.getenv("PICHO_RELEASE_ROOT", "/var/lib/picho/releases"))
POLL_SECONDS = float(os.getenv("PICHO_PUBLISHER_POLL_SECONDS", "3"))
WORKER_ID = os.getenv("PICHO_PUBLISHER_ID", socket.gethostname())
MAX_FILES = 10_000
MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_UNPACKED_BYTES = 500 * 1024 * 1024


def connect():
    return psycopg.connect(
        host=os.getenv("PGHOST", "db"), port=int(os.getenv("PGPORT", "5432")),
        dbname=os.getenv("PGDATABASE", "picho"), user=os.getenv("PGUSER", "picho"),
        password=os.getenv("PGPASSWORD", ""), connect_timeout=5,
    )


def safe_relative(name: str) -> PurePosixPath:
    if not name or "\x00" in name or "\\" in name:
        raise ValueError("archive_path_invalid")
    rel = PurePosixPath(name)
    if rel.is_absolute() or any(part in ("", ".", "..") for part in rel.parts):
        raise ValueError("archive_path_traversal_rejected")
    return rel


def extract_static_archive(archive_path: Path, staging: Path) -> None:
    total = 0
    seen = set()
    with zipfile.ZipFile(archive_path) as archive:
        entries = archive.infolist()
        if not entries or len(entries) > MAX_FILES:
            raise ValueError("archive_file_count_invalid")
        for entry in entries:
            rel = safe_relative(entry.filename)
            normalized = rel.as_posix()
            if normalized in seen:
                raise ValueError("archive_duplicate_path_rejected")
            seen.add(normalized)
            mode = (entry.external_attr >> 16) & 0xFFFF
            if mode and (mode & 0o170000) == 0o120000:
                raise ValueError("archive_symlink_rejected")
            if entry.flag_bits & 0x1:
                raise ValueError("encrypted_archive_entries_not_supported")
            if entry.is_dir():
                (staging / Path(*rel.parts)).mkdir(parents=True, exist_ok=True)
                continue
            if entry.file_size > MAX_FILE_BYTES:
                raise ValueError("archive_file_too_large")
            total += entry.file_size
            if total > MAX_UNPACKED_BYTES:
                raise ValueError("archive_unpacked_size_limit_exceeded")
            destination = staging.joinpath(*rel.parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            with archive.open(entry, "r") as source, destination.open("xb") as target:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > MAX_FILE_BYTES or written > entry.file_size:
                        raise ValueError("archive_file_size_invalid")
                    target.write(chunk)
            if written != entry.file_size:
                raise ValueError("archive_file_size_invalid")
            os.chmod(destination, 0o644)
        if not (staging / "index.html").is_file():
            raise ValueError("root_index_html_required")
        if archive.testzip() is not None:
            raise ValueError("archive_crc_check_failed")


def claim_deployment():
    with connect() as db:
        row = db.execute(
            """SELECT d.id,d.customer_id,d.site_id,d.artifact_sha256,d.artifact_size_bytes,
                      a.storage_key,c.slug,s.slug
               FROM picho.deployments d
               JOIN picho.artifacts a ON a.customer_id=d.customer_id AND a.sha256=d.artifact_sha256
               JOIN picho.customers c ON c.id=d.customer_id
               JOIN picho.sites s ON s.id=d.site_id AND s.customer_id=d.customer_id
               WHERE a.validation_status='validated'
                 AND (d.status='validated' OR
                      (d.status='publishing' AND d.publish_locked_at < now()-interval '10 minutes'))
               ORDER BY d.created_at
               LIMIT 1 FOR UPDATE OF d SKIP LOCKED"""
        ).fetchone()
        if row is None:
            return None
        db.execute(
            """UPDATE picho.deployments SET status='publishing',publish_locked_at=now(),
                      publish_worker_id=%s,publication_error=NULL,updated_at=now()
               WHERE id=%s""", (WORKER_ID, row[0])
        )
        return row


def publish_release(row) -> Path:
    deployment_id, customer_id, site_id, _digest, _size, storage_key, customer_slug, site_slug = row
    artifact_root = ARTIFACT_ROOT.resolve()
    archive_path = (artifact_root / storage_key).resolve()
    if artifact_root not in archive_path.parents:
        raise ValueError("artifact_storage_path_invalid")
    if archive_path.stat().st_size != _size:
        raise ValueError("artifact_size_mismatch")
    digest = hashlib.sha256()
    with archive_path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != _digest.strip():
        raise ValueError("artifact_sha256_mismatch")
    site_root = RELEASE_ROOT / str(customer_id) / str(site_id)
    site_root.mkdir(parents=True, exist_ok=True)
    site_root = site_root.resolve()
    release = site_root / str(deployment_id)
    if not release.exists():
        staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=site_root))
        try:
            extract_static_archive(archive_path, staging)
            os.rename(staging, release)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise
    if not (release / "index.html").is_file():
        raise ValueError("existing_release_invalid")
    pointer_tmp = site_root / (".current-" + uuid.uuid4().hex)
    os.symlink(str(deployment_id), pointer_tmp)
    os.replace(pointer_tmp, site_root / "current")
    return release


def finish_deployment(row, error: str | None):
    deployment_id = row[0]
    with connect() as db:
        if error is None:
            db.execute(
                """UPDATE picho.deployments SET status='active',published_at=now(),
                          publish_locked_at=NULL,publish_worker_id=NULL,publication_error=NULL,
                          updated_at=now()
                   WHERE id=%s AND status='publishing' AND publish_worker_id=%s""",
                (deployment_id, WORKER_ID),
            )
        else:
            db.execute(
                """UPDATE picho.deployments SET status='failed',publication_error=%s,
                          publish_locked_at=NULL,publish_worker_id=NULL,updated_at=now()
                   WHERE id=%s AND status='publishing' AND publish_worker_id=%s""",
                (error[:240], deployment_id, WORKER_ID),
            )


def process_one() -> bool:
    row = claim_deployment()
    if row is None:
        return False
    try:
        publish_release(row)
    except (OSError, ValueError, zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
        finish_deployment(row, str(exc) or "publication_failed")
    else:
        finish_deployment(row, None)
    return True


def main():
    RELEASE_ROOT.mkdir(parents=True, exist_ok=True)
    print(f"Picho static publisher started: {WORKER_ID}", flush=True)
    while True:
        try:
            if not process_one():
                time.sleep(POLL_SECONDS)
        except psycopg.Error as exc:
            print(f"database operation failed: {type(exc).__name__}", flush=True)
            time.sleep(max(POLL_SECONDS, 5))


if __name__ == "__main__":
    main()
