# PH-MAIL-03 — Provisioning Adapter Contract

## Status

**Implementation status: private adapter and worker integration implemented; runtime acceptance pending.**

The control-plane provisioning outbox and isolated worker send lifecycle requests to a private HTTPS adapter. The adapter updates Postfix maps and stores DKIM key material without database or Docker-socket access. This milestone does not claim that public mail service is deployed or production-qualified.

## Flow

1. A customer mailbox or alias lifecycle request is committed together with a durable provisioning job in PostgreSQL.
2. The worker claims one job with `FOR UPDATE SKIP LOCKED` and a 60-second lease.
3. The worker sends the job to the configured adapter over HTTPS.
4. Every request carries a stable `Idempotency-Key`, bearer token, timestamp and HMAC-SHA256 signature bound to the HTTP method, request path, timestamp and raw body.
5. The adapter validates token/signature, a five-minute timestamp window, request size, payload shape and idempotency. It applies the operation with atomic map/key file replacement and persists the idempotency result.
6. The worker marks the job complete only after a successful adapter response. Mailbox creation, suspension, reactivation and deletion statuses are advanced only after adapter acknowledgement.
7. Failures retry with bounded exponential backoff. After 12 attempts the job enters the dead state for operator investigation.

The worker is the tenant-aware boundary: it claims jobs scoped by tenant/resource and enriches suspend, reactivate and delete requests using a database join on mailbox and domain tenant ownership. The adapter intentionally has no PostgreSQL connection.

## Adapter API contract

Base URL is configured by `PICHO_MAIL_PROVISIONER_URL`. The shared bearer/HMAC secret is configured by `PICHO_MAIL_PROVISIONER_TOKEN`; use a unique random value of at least 32 bytes and never commit it.

| Action | Method | Path |
|---|---|---|
| mailbox_create | POST | `/v1/mailboxes` |
| mailbox_password_change | PATCH | `/v1/mailboxes/{resource_id}/password` |
| mailbox_quota_change | PATCH | `/v1/mailboxes/{resource_id}/quota` |
| mailbox_suspend | POST | `/v1/mailboxes/{resource_id}/suspend` |
| mailbox_reactivate | POST | `/v1/mailboxes/{resource_id}/reactivate` |
| mailbox_delete | DELETE | `/v1/mailboxes/{resource_id}` |
| alias_create | POST | `/v1/aliases` |
| domain_dkim_configure | POST | `/v1/domains/{resource_id}/dkim` |

The JSON body is serialized with sorted keys and compact separators. The signature input is the UTF-8 byte sequence:

```text
timestamp + newline + HTTP_METHOD + newline + REQUEST_PATH + newline + raw_body
```

The signature is the lowercase hexadecimal HMAC-SHA256 digest of that input using the shared secret.

Headers:
- `Authorization: Bearer <token>`
- `Idempotency-Key: <stable-key>`
- `X-Picho-Timestamp: <unix-seconds>`
- `X-Picho-Signature: <hex-hmac>`

Mailbox password hashes use Dovecot-compatible SHA512-CRYPT (`$6$`) and are never returned or logged. For DKIM configuration, the worker decrypts the encrypted private key in memory using the separately configured 32-byte `PICHO_MAIL_DKIM_ENCRYPTION_KEY` and sends the PEM only over authenticated TLS. The adapter installs it atomically with mode 0640, owned by adapter UID/GID 10001. The isolated Rspamd service receives supplemental group 10001 and a read-only mount; Postfix and the control-plane API do not mount the DKIM volume. The adapter never logs the key.

## Server-side effects

- Mailbox creation adds the verified domain to `virtual_domains` and the mailbox Maildir path to `virtual_mailboxes`.
- Suspension removes the mailbox recipient map entry; reactivation restores it.
- Deletion removes the mailbox entry and aliases that point to the deleted mailbox.
- Alias creation updates `virtual_aliases`.
- Password and quota changes are acknowledged by the adapter after the control plane has updated PostgreSQL; Dovecot reads the current hash and quota from PostgreSQL.
- DKIM configuration installs the private key into a dedicated persistent volume for the later Rspamd signing integration.

Postfix mounts the map volume read-only. The adapter is the only container with write access to that volume. Updates use a file lock, temporary files, fsync and atomic rename.

## Isolation and deployment

- The worker, Postfix, Dovecot and adapter are opt-in under the Compose `mail` profile.
- The adapter is attached only to `picho_mail`, has no published host port and has no Docker socket or database credentials.
- The worker joins the database network and private mail bridge. It remains idle unless both adapter URL and token are configured.
- Set `PICHO_MAIL_ADAPTER_DNS_ALIAS` to a hostname included in the adapter TLS certificate SAN. The certificate chain must be trusted by the worker. Set `PICHO_MAIL_PROVISIONER_URL=https://<hostname>:8443`.
- Adapter TLS files are mounted read-only. The entrypoint stages the private key into a runtime tmpfs with mode 0400 before dropping to the unprivileged adapter user.
- The adapter stores its idempotency ledger and DKIM keys in separate persistent volumes.

## Acceptance criteria

- [x] Durable, tenant-scoped provisioning jobs and bounded retries.
- [x] HTTPS-only worker endpoint validation and minimum token length.
- [x] Bearer token, timestamp freshness and constant-time HMAC validation.
- [x] HMAC signature binds timestamp, method, path and body.
- [x] Idempotency replay returns the stored result; key reuse with a different body is rejected.
- [x] Atomic Postfix map updates and read-only Postfix map mount.
- [x] Dovecot SASL uses a dedicated shared Unix socket, not a network auth listener.
- [x] DKIM key installation uses mode 0640 for the dedicated Rspamd reader group; the Rspamd mount is read-only.
- [ ] Runtime acceptance on an isolated mail host, including TLS trust, lifecycle delivery and restart/recovery tests.
- [x] Rspamd milter integration, authenticated-only DKIM signing and inbound filtering are implemented in PH-MAIL-05; runtime acceptance remains pending.

## Not included in this milestone

This adapter does not qualify public SMTP ingress, external delivery, SPF/DKIM/DMARC alignment, Rspamd filtering, webmail, stable IP/PTR, monitoring or backup/restore. Do not enable customer mail or expose mail ports until PH-MAIL-08 production acceptance is complete.
