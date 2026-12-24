"""Picho artifact validation worker.

This worker only verifies uploaded ZIP artifacts. It never runs customer code,
executes build commands, or publishes a website.
"""
import hashlib
import os
import socket
import time
import zipfile
from pathlib import Path, PurePosixPath

import psycopg

MAX_ARCHIVE_BYTES = 100 * 1024 * 1024
MAX_UNPACKED_BYTES = 500 * 1024 * 1024
MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_FILES = 10_000
MAX_COMPRESSION_RATIO = 1_000
POLL_SECONDS = float(os.getenv("PICHO_WORKER_POLL_SECONDS", "3"))
WORKER_ID = os.getenv("PICHO_WORKER_ID", socket.gethostname())
ARTIFACT_ROOT = Path(os.getenv("PICHO_ARTIFACT_ROOT", "/var/lib/picho/artifacts"))


def connect():
    return psycopg.connect(
        host=os.getenv("PGHOST", "db"),
        port=int(os.getenv("PGPORT", "5432")),
        dbname=os.getenv("PGDATABASE", "picho"),
        user=os.getenv("PGUSER", "picho"),
        password=os.getenv("PGPASSWORD", ""),
        connect_timeout=5,
    )


def claim_artifact():
    with connect() as connection:
        row = connection.execute(
            """SELECT customer_id,sha256,size_bytes,storage_key
               FROM picho.artifacts
               WHERE validation_status='pending'
                  OR (validation_status='validating' AND locked_at < now() - interval '10 minutes')
               ORDER BY created_at
               LIMIT 1 FOR UPDATE SKIP LOCKED"""
        ).fetchone()
        if row is None:
            return None
        connection.execute(
            """UPDATE picho.artifacts
               SET validation_status='validating',locked_at=now(),worker_id=%s,validation_error=NULL
               WHERE customer_id=%s AND sha256=%s""",
            (WORKER_ID, row[0], row[1]),
        )
        return row


def validate_archive(path: Path, expected_sha256: str, expected_size: int) -> None:
    if not path.is_file():
        raise ValueError("artifact_file_missing")
    if path.stat().st_size != expected_size or expected_size > MAX_ARCHIVE_BYTES:
        raise ValueError("artifact_size_mismatch_or_limit_exceeded")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != expected_sha256.strip():
        raise ValueError("artifact_sha256_mismatch")

    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if not entries or len(entries) > MAX_FILES:
                raise ValueError("archive_file_count_invalid")
            unpacked = 0
            names = set()
            has_index = False
            for entry in entries:
                name = entry.filename
                if not name or "\x00" in name or "\\" in name:
                    raise ValueError("archive_path_invalid")
                relative = PurePosixPath(name)
                if relative.is_absolute() or any(part in ("", ".", "..") for part in relative.parts):
                    raise ValueError("archive_path_traversal_rejected")
                normalized = relative.as_posix()
                if normalized in names:
                    raise ValueError("archive_duplicate_path_rejected")
                names.add(normalized)
                if entry.flag_bits & 0x1:
                    raise ValueError("encrypted_archive_entries_not_supported")
                mode = (entry.external_attr >> 16) & 0xFFFF
                if mode and (mode & 0o170000) == 0o120000:
                    raise ValueError("archive_symlink_rejected")
                if entry.file_size > MAX_FILE_BYTES:
                    raise ValueError("archive_file_too_large")
                unpacked += entry.file_size
                if unpacked > MAX_UNPACKED_BYTES:
                    raise ValueError("archive_unpacked_size_limit_exceeded")
                if entry.file_size and entry.compress_size == 0:
                    raise ValueError("archive_compression_ratio_invalid")
                if entry.compress_size and entry.file_size / entry.compress_size > MAX_COMPRESSION_RATIO:
                    raise ValueError("archive_compression_ratio_limit_exceeded")
                if normalized == "index.html" and not entry.is_dir():
                    has_index = True
            if not has_index:
                raise ValueError("root_index_html_required")
            corrupt = archive.testzip()
            if corrupt is not None:
                raise ValueError("archive_crc_check_failed")
    except zipfile.BadZipFile:
        raise ValueError("zip_archive_required") from None


def finish_artifact(row, error: str | None):
    customer_id, sha256, _size, _storage_key = row
    with connect() as connection:
        if error is None:
            updated = connection.execute(
                """UPDATE picho.artifacts
                   SET validation_status='validated',validated_at=now(),locked_at=NULL,worker_id=NULL
                   WHERE customer_id=%s AND sha256=%s AND worker_id=%s
                   RETURNING sha256""",
                (customer_id, sha256, WORKER_ID),
            ).fetchone()
            if updated is None:
                return
            connection.execute(
                """UPDATE picho.deployments SET status='validated',updated_at=now()
                   WHERE customer_id=%s AND artifact_sha256=%s AND status='requested'""",
                (customer_id, sha256),
            )
        else:
            updated = connection.execute(
                """UPDATE picho.artifacts
                   SET validation_status='rejected',validation_error=%s,validated_at=now(),
                       locked_at=NULL,worker_id=NULL
                   WHERE customer_id=%s AND sha256=%s AND worker_id=%s
                   RETURNING sha256""",
                (error[:240], customer_id, sha256, WORKER_ID),
            ).fetchone()
            if updated is None:
                return
            connection.execute(
                """UPDATE picho.deployments SET status='failed',updated_at=now()
                   WHERE customer_id=%s AND artifact_sha256=%s AND status='requested'""",
                (customer_id, sha256),
            )


def process_one() -> bool:
    row = claim_artifact()
    if row is None:
        return False
    customer_id, sha256, size, storage_key = row
    try:
        root = ARTIFACT_ROOT.resolve()
        path = (root / storage_key).resolve()
        if root not in path.parents:
            raise ValueError("artifact_storage_path_invalid")
        validate_archive(path, sha256, size)
    except (OSError, ValueError, zipfile.LargeZipFile) as exc:
        finish_artifact(row, str(exc) or "artifact_validation_failed")
    else:
        finish_artifact(row, None)
    return True


def main():
    print(f"Picho artifact validator started: {WORKER_ID}", flush=True)
    while True:
        try:
            if not process_one():
                time.sleep(POLL_SECONDS)
        except psycopg.Error as exc:
            print(f"database operation failed: {type(exc).__name__}", flush=True)
            time.sleep(max(POLL_SECONDS, 5))


if __name__ == "__main__":
    main()
