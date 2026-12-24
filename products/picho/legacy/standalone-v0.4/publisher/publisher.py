"""Picho static-site publisher.

Publishes validated static ZIP files only. It never executes customer code.
"""
import hashlib
import http.server
import os
import re
import shutil
import socket
import stat
import tempfile
import threading
import urllib.error
import urllib.request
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


def verify_release_tree(release: Path) -> None:
    """Check a release tree before exposing it through the active pointer."""
    if release.is_symlink() or not release.is_dir():
        raise ValueError("release_root_invalid")
    count = 0
    total = 0
    index_found = False
    pending = [release]
    while pending:
        directory = pending.pop()
        try:
            entries = list(os.scandir(directory))
        except OSError as exc:
            raise ValueError("release_tree_unreadable") from exc
        for entry in entries:
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError as exc:
                raise ValueError("release_tree_unreadable") from exc
            if stat.S_ISLNK(info.st_mode):
                raise ValueError("release_symlink_rejected")
            if stat.S_ISDIR(info.st_mode):
                pending.append(Path(entry.path))
                continue
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("release_file_type_invalid")
            count += 1
            total += info.st_size
            if count > MAX_FILES:
                raise ValueError("release_file_count_limit_exceeded")
            if total > MAX_UNPACKED_BYTES:
                raise ValueError("release_size_limit_exceeded")
            if Path(entry.path) == release / "index.html":
                if info.st_size == 0:
                    raise ValueError("release_index_empty")
                try:
                    with open(entry.path, "rb") as stream:
                        if not stream.read(1):
                            raise ValueError("release_index_unreadable")
                except OSError as exc:
                    raise ValueError("release_index_unreadable") from exc
                index_found = True
    if not index_found:
        raise ValueError("release_index_missing")



class _ReleaseHandler(http.server.SimpleHTTPRequestHandler):
    """Serve one immutable release for an isolated loopback HTTP smoke test."""

    def log_message(self, _format, *_args):
        pass


def probe_release_http(release: Path, timeout: float = 3.0) -> tuple[int, int]:
    """Require a real HTTP 200 response containing the release's root index."""
    if not release.is_dir():
        raise ValueError("health_check_release_missing")
    handler = lambda *args, **kwargs: _ReleaseHandler(*args, directory=str(release), **kwargs)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    started = time.monotonic()
    try:
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}/"
        with urllib.request.urlopen(url, timeout=timeout) as response:
            body = response.read(MAX_FILE_BYTES + 1)
            if response.status != 200 or not body or len(body) > MAX_FILE_BYTES:
                raise ValueError("health_check_http_response_invalid")
            if not body.lstrip().lower().startswith((b"<!doctype html", b"<html")):
                raise ValueError("health_check_index_not_html")
            return response.status, int((time.monotonic() - started) * 1000)
    except (OSError, urllib.error.URLError, TimeoutError) as exc:
        raise ValueError("health_check_http_failed") from exc
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=timeout)


def current_release_target(site_root: Path) -> str | None:
    pointer = site_root / "current"
    if not pointer.is_symlink():
        return None
    target = os.readlink(pointer)
    if not target or Path(target).is_absolute() or ".." in Path(target).parts:
        raise ValueError("current_release_pointer_invalid")
    return target


def restore_current_release(site_root: Path, previous_target: str | None) -> None:
    """Restore the prior immutable release, or remove a first failed activation."""
    pointer = site_root / "current"
    if previous_target is None:
        try:
            pointer.unlink()
        except FileNotFoundError:
            pass
        return
    target = site_root / previous_target
    if not target.is_dir() or target.is_symlink():
        raise ValueError("previous_release_unavailable")
    temporary = site_root / (".current-restore-" + uuid.uuid4().hex)
    os.symlink(previous_target, temporary)
    os.replace(temporary, pointer)

def claim_deployment():
    with connect() as db:
        row = db.execute(
            """SELECT d.id,d.customer_id,d.site_id,d.artifact_sha256,d.artifact_size_bytes,
                      a.storage_key,d.publication_action,d.rollback_target_id,d.domain_id,dom.fqdn
               FROM picho.deployments d
               JOIN picho.artifacts a ON a.customer_id=d.customer_id AND a.sha256=d.artifact_sha256
               JOIN picho.sites s ON s.id=d.site_id AND s.customer_id=d.customer_id
               JOIN picho.customers c ON c.id=d.customer_id
               JOIN picho.hosting_services hs
                    ON hs.id=s.hosting_service_id AND hs.customer_id=s.customer_id
               LEFT JOIN picho.domains dom ON dom.id=d.domain_id AND dom.customer_id=d.customer_id
                    AND dom.status IN ('verified','active')
               WHERE c.status='active' AND s.status='active' AND hs.status='active'
                 AND (d.domain_id IS NULL OR dom.id IS NOT NULL)
                 AND a.validation_status='validated'
                 AND (d.status='validated' OR
                      (d.status='publishing' AND d.publish_locked_at < now()-interval '10 minutes'))
                 AND (d.publication_action='publish' OR EXISTS (
                      SELECT 1 FROM picho.deployments target
                      WHERE target.id=d.rollback_target_id
                        AND target.customer_id=d.customer_id AND target.site_id=d.site_id
                        AND target.published_at IS NOT NULL))
                 AND (s.publish_locked_at IS NULL OR
                      s.publish_locked_at < now()-interval '10 minutes')
               ORDER BY d.created_at
               LIMIT 1 FOR UPDATE OF d,s SKIP LOCKED"""
        ).fetchone()
        if row is None:
            return None
        db.execute(
            """UPDATE picho.deployments SET status='publishing',publish_locked_at=now(),
                      publish_worker_id=%s,publication_error=NULL,updated_at=now()
               WHERE id=%s""", (WORKER_ID, row[0])
        )
        db.execute(
            """UPDATE picho.sites SET publish_locked_at=now(),publish_worker_id=%s
               WHERE id=%s""", (WORKER_ID, row[2])
        )
        return row


def publish_release(row) -> Path:
    deployment_id, customer_id, site_id, _digest, _size, storage_key, action, rollback_target_id, _domain_id, fqdn = row
    site_root = RELEASE_ROOT / str(customer_id) / str(site_id)
    site_root.mkdir(parents=True, exist_ok=True)
    site_root = site_root.resolve()

    if action == "rollback":
        if rollback_target_id is None:
            raise ValueError("rollback_target_missing")
        release = site_root / str(rollback_target_id)
        if not release.is_dir() or not (release / "index.html").is_file():
            raise ValueError("rollback_release_not_found")
        verify_release_tree(release)
        active_release_id = str(rollback_target_id)
    else:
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
        release = site_root / str(deployment_id)
        if not release.exists():
            staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=site_root))
            try:
                extract_static_archive(archive_path, staging)
                os.rename(staging, release)
            except Exception:
                shutil.rmtree(staging, ignore_errors=True)
                raise
        verify_release_tree(release)
        active_release_id = str(deployment_id)

    # Prepare the host mapping first. The final current-pointer swap is the
    # publication commit point, so a domain-map error cannot expose a new release.
    if fqdn:
        if not re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", fqdn):
            raise ValueError("domain_name_invalid")
        domain_root = RELEASE_ROOT / "domains"
        domain_root.mkdir(parents=True, exist_ok=True)
        domain_link = domain_root / fqdn
        if domain_link.exists() and not domain_link.is_symlink():
            raise ValueError("domain_route_path_conflict")
        domain_tmp = domain_root / (".domain-" + uuid.uuid4().hex)
        os.symlink(f"../{customer_id}/{site_id}/current", domain_tmp)
        os.replace(domain_tmp, domain_link)

    pointer_tmp = site_root / (".current-" + uuid.uuid4().hex)
    os.symlink(active_release_id, pointer_tmp)
    os.replace(pointer_tmp, site_root / "current")
    return release


def finish_deployment(row, error: str | None, health_status: str = 'not_run', health_http_status: int | None = None, health_duration_ms: int | None = None):
    deployment_id = row[0]
    with connect() as db:
        if error is None:
            owned = db.execute(
                """SELECT id,site_id FROM picho.deployments
                   WHERE id=%s AND status='publishing' AND publish_worker_id=%s FOR UPDATE""",
                (deployment_id, WORKER_ID),
            ).fetchone()
            if owned is None:
                return
            db.execute(
                """UPDATE picho.deployments SET status='rolled_back',updated_at=now()
                   WHERE site_id=%s AND status='active' AND id<>%s""",
                (owned[1], deployment_id),
            )
            db.execute(
                """UPDATE picho.deployments SET status='active',published_at=COALESCE(published_at,now()),
                          publish_locked_at=NULL,publish_worker_id=NULL,publication_error=NULL,
                          health_check_status=%s,health_checked_at=now(),health_http_status=%s,
                          health_duration_ms=%s,health_error=NULL,updated_at=now()
                   WHERE id=%s AND status='publishing' AND publish_worker_id=%s""",
                (health_status, health_http_status, health_duration_ms, deployment_id, WORKER_ID),
            )
            db.execute(
                """UPDATE picho.sites SET publish_locked_at=NULL,publish_worker_id=NULL
                   WHERE id=%s AND publish_worker_id=%s""",
                (owned[1], WORKER_ID),
            )
        else:
            db.execute(
                """UPDATE picho.deployments SET status='failed',publication_error=%s,
                          publish_locked_at=NULL,publish_worker_id=NULL,
                          health_check_status=%s,health_checked_at=CASE WHEN %s='failed' THEN now() ELSE NULL END,
                          health_http_status=%s,health_duration_ms=%s,health_error=%s,updated_at=now()
                   WHERE id=%s AND status='publishing' AND publish_worker_id=%s""",
                (error[:240], health_status, health_status, health_http_status, health_duration_ms, error[:240] if health_status == 'failed' else None, deployment_id, WORKER_ID),
            )
            db.execute(
                """UPDATE picho.sites SET publish_locked_at=NULL,publish_worker_id=NULL
                   WHERE id=%s AND publish_worker_id=%s""",
                (row[2], WORKER_ID),
            )


def process_one() -> bool:
    row = claim_deployment()
    if row is None:
        return False
    site_root = RELEASE_ROOT / str(row[1]) / str(row[2])
    previous_target = None
    health_status = 'not_run'
    health_http_status = None
    health_duration_ms = None
    try:
        site_root.mkdir(parents=True, exist_ok=True)
        previous_target = current_release_target(site_root)
        release = publish_release(row)
        health_status = 'failed'
        health_http_status, health_duration_ms = probe_release_http(release)
        health_status = 'healthy'
    except (OSError, ValueError, zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
        try:
            restore_current_release(site_root, previous_target)
        except (OSError, ValueError) as restore_exc:
            finish_deployment(row, f"health_check_failed_restore_failed:{restore_exc}", health_status, health_http_status, health_duration_ms)
        else:
            finish_deployment(row, str(exc) or "publication_failed", health_status, health_http_status, health_duration_ms)
    else:
        finish_deployment(row, None, health_status, health_http_status, health_duration_ms)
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
