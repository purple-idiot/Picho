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
