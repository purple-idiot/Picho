# Picho Hosting Operations

## PH-05.1: PostgreSQL backup and restore

These host-side scripts manage the Picho PostgreSQL database using the existing Compose service. They do not publish the API or change firewall rules.

### Backup

From the deployment directory:

```bash
cd products/picho/deploy
sudo bash ./ops/backup.sh
```

The default backup directory is `/var/backups/picho`. Override it with `PICHO_BACKUP_DIR`. Files are PostgreSQL custom-format dumps with a matching SHA-256 file. The script uses a restrictive umask, creates the directory with mode 0700, writes dump/checksum files with mode 0600, and atomically renames completed files into place.

Retention defaults to 14 days. Set `PICHO_BACKUP_RETENTION_DAYS` to a positive integer to change it. Retention is applied only to matching Picho dump files in the selected backup directory.

Example with an alternate directory and 30-day retention:

```bash
sudo env PICHO_BACKUP_DIR=/mnt/encrypted-backups/picho PICHO_BACKUP_RETENTION_DAYS=30 bash ./ops/backup.sh
```

### Verify a backup

```bash
sudo bash ./ops/verify-backup.sh /var/backups/picho/picho-db-YYYYMMDDTHHMMSSZ.dump
```

Verification checks the adjacent SHA-256 file and asks PostgreSQL's `pg_restore --list` to parse the archive. This checks archive integrity and readability; it is not a full restore drill.

### Restore a backup

**Restore replaces objects in the target `picho` database. Confirm the host, database and backup before proceeding.**

```bash
sudo env PICHO_RESTORE_CONFIRM=YES bash ./ops/restore.sh /var/backups/picho/picho-db-YYYYMMDDTHHMMSSZ.dump
```

The restore script verifies the archive first, stops the API and deployment workers, restores into the existing `picho` database, and starts the Compose stack again. If restore fails, application services remain stopped so an operator can inspect the database rather than serving a partially restored state.

### Important scope and recovery limitations

- This milestone backs up **PostgreSQL only**.
- Uploaded artifacts and published release files live in separate Docker volumes (`picho_artifacts` and `picho_releases`). They are not included in this dump. Losing those volumes can leave restored database records pointing to missing content.
- Caddy certificate/account state is stored separately in `picho_caddy_data` and `picho_caddy_config`; it is not included.
- A backup on the same VPS is not disaster recovery. Copy backups to a separate, access-controlled, encrypted off-host destination and test restoration there before relying on them.
- Do not commit backup files, database credentials, JWT secrets or encryption keys to Git.
- Protect the backup directory and any off-host copy as customer data. Restrict access and use encrypted storage/transport.
- No automatic scheduler, off-site replication, volume snapshots, point-in-time recovery, backup alerting or demonstrated full-platform restore is included in PH-05.1.

## Operational sequence before a production launch

1. Provision and harden the Ubuntu host and Docker Engine.
2. Configure secret storage, firewall policy and monitored operator access.
3. Deploy the stack with loopback listeners until the access design is approved.
4. Take a database backup and verify its checksum/archive.
5. Perform a restore drill against a disposable environment.
6. Back up artifacts, releases and Caddy state using a consistent snapshot strategy.
7. Copy backups off-host and verify restore from that destination.
8. Only then complete external DNS, TLS and customer acceptance tests.

PH-05.1 is a database operations foundation, not production disaster-recovery certification.

## PH-05.2: encrypted off-site full-platform backup

PH-05.2 uses [Restic](https://restic.net/) on the Ubuntu host. Restic encrypts backup contents before sending them to its repository. Supported repository backends depend on the installed Restic build; SFTP and S3-compatible examples are shown below.

### Configure the remote repository

Install Restic on the host and configure a repository on a separate system or cloud account. Do not use a directory on the same VPS as the only backup destination.

Create a password file and environment file outside the Git checkout:

```bash
sudo install -d -m 700 /etc/picho
sudo sh -c 'umask 077; openssl rand -base64 48 > /etc/picho/restic-password'
sudo install -m 600 products/picho/deploy/ops/restic.env.example /etc/picho/restic.env
sudoedit /etc/picho/restic.env
sudo chmod 600 /etc/picho/restic.env /etc/picho/restic-password
```

Set `RESTIC_REPOSITORY` to your actual off-host destination and `RESTIC_PASSWORD_FILE=/etc/picho/restic-password`. For S3, add the provider credentials and region in that protected environment file or use the provider's supported instance-role mechanism. For SFTP, configure key-based SSH access for the backup account.

Initialize the repository once:

```bash
sudo bash -c 'set -a; source /etc/picho/restic.env; set +a; restic init'
```

Keep the repository password in a separate secure recovery location. Losing it makes encrypted backups unrecoverable. Never commit it or provider credentials to Git.

### Run a full backup

```bash
sudo bash -c 'set -a; source /etc/picho/restic.env; set +a; bash /opt/picho/products/picho/deploy/ops/full-backup.sh'
```

The script:
1. Stops the API, artifact worker, static publisher and Caddy to pause writes.
2. Takes a PostgreSQL custom-format dump.
3. Stops PostgreSQL and archives its data volume plus artifact, release, Caddy data and Caddy config volumes.
4. Uploads the staged snapshot to Restic (encrypted by Restic).
5. Checks the repository and applies a 14-daily, 8-weekly and 12-monthly retention policy.
6. Restarts the Compose stack, including on an ordinary script failure.

This creates a short service interruption. Schedule it during a maintenance window and size the timeout for the actual data volume and network throughput. A host crash or power loss during the backup window can still require operator recovery.

### Schedule daily backups

The repository includes systemd service and timer units. They assume the checkout is deployed at `/opt/picho`:

```bash
sudo install -m 644 products/picho/deploy/systemd/picho-backup.service /etc/systemd/system/
sudo install -m 644 products/picho/deploy/systemd/picho-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now picho-backup.timer
sudo systemctl list-timers picho-backup.timer
```

The timer runs daily at 02:30 local host time with up to 30 minutes of randomized delay and catches up after downtime. Inspect `systemctl status picho-backup.timer` and `journalctl -u picho-backup.service`. The systemd service reads credentials from `/etc/picho/restic.env`; keep that file root-readable only.

### Restore a full-platform snapshot

**This operation destructively replaces all Picho persistent Docker volumes and the database. Verify the selected Restic snapshot and target host first.**

```bash
sudo bash -c 'set -a; source /etc/picho/restic.env; set +a; PICHO_FULL_RESTORE_CONFIRM=YES bash /opt/picho/products/picho/deploy/ops/full-restore.sh latest'
```

You may pass a specific Restic snapshot ID instead of `latest`. The script downloads the snapshot to a private temporary directory, validates its manifest and archive paths, stops Picho services, replaces the named Docker volume contents, restores PostgreSQL and starts the stack. Review Compose status and perform authenticated API, static-site and domain/TLS smoke tests before reopening traffic.

The restore script intentionally leaves services stopped if it encounters a failure after stopping them. Do not rerun blindly; inspect the target volumes and database first. A restore drill on a disposable host is mandatory before relying on this process.

### Recovery boundaries

- The full snapshot covers PostgreSQL, uploaded artifacts, published releases and both Caddy state volumes.
- It does not include the host OS, Docker Engine configuration, DNS provider settings, firewall rules, SSH keys, `/etc/picho/restic.env`, the Restic password file or external provider credentials. Back those up separately using an approved secrets and infrastructure recovery process.
- Restic repository checks are not a substitute for an actual restore drill.
- The current full backup stops application services while archiving volumes. This is a simple consistency strategy with downtime, not zero-downtime snapshots or point-in-time recovery.
- Retention is applied to snapshots carrying the `picho-full-platform` tag. Do not share this repository with unrelated backup jobs unless the retention policy is reviewed.
- Off-host availability, SFTP/S3 credentials, network access and restore speed have not been verified from a live Picho VPS.

## PH-06.1: private beta preflight and domain smoke test

Run the host preflight after creating the deployment environment file:

```bash
cd /opt/picho/products/picho/deploy
sudo chmod 600 .env
sudo bash ./ops/preflight.sh
```

Before a public beta, require non-loopback listeners and standard ports:

```bash
sudo env PICHO_PREFLIGHT_REQUIRE_PUBLIC=YES bash ./ops/preflight.sh
```

The preflight validates environment-file permissions, required host commands, non-placeholder database/JWT secrets, ACME contact email and Compose configuration. Public mode additionally requires non-loopback bind addresses and ports 80/443. This is a configuration check only; it cannot verify cloud firewalls, DNS, public reachability, tenant isolation or live TLS.

### PH-06.3 production host security audit

After provisioning and hardening the Ubuntu 24.04 VPS, run the read-only host audit:

```bash
sudo bash ./ops/host-security-audit.sh
```

The audit checks:
- Ubuntu 24.04 and Docker Engine/Compose availability;
- UFW active with default inbound deny;
- effective SSH policy with public-key authentication enabled, password authentication disabled and root password login disabled;
- NTP synchronization;
- available root filesystem space and memory (defaults: 15% disk and 1024 MiB memory; override with `PICHO_MIN_DISK_AVAILABLE_PCT` and `PICHO_MIN_MEMORY_AVAILABLE_MB`);
- no wildcard TCP listeners on PostgreSQL port 5432 or API port 8000.

It is intentionally read-only. It does not install packages, edit SSH/firewall rules, or open ports. If SSH hardening is needed, keep an existing authenticated session open and validate a second key-based session before closing it. Do not run a firewall change remotely without a tested recovery path.

This is a host-level gate, not cloud perimeter validation. Independently capture provider firewall/security-group rules, DNS A/AAAA resolution, inbound TCP 80/443 reachability and ACME issuance evidence. A clean host audit alone does not authorize public exposure.


After a customer domain is verified and attached to a published site, run:

```bash
sudo bash ./ops/beta-smoke.sh customer.example
```

The domain smoke test requires a valid public TLS certificate, HTTP-to-HTTPS redirect and a non-empty HTML response. It does not replace browser testing, application-specific checks, load testing or continuous monitoring.

See [PH-06 Private Beta Readiness](../PH-06-private-beta-readiness.md) for the complete no-go/go gates and required evidence. Do not treat successful script execution or CI as production acceptance.
