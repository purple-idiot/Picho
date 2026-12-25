# Picho Hosting — PH-02 Authentication Baseline

**Status:** Implemented on the feature branch; requires CI and security review  
**Scope:** Operator authentication foundation  
**Not a production identity system:** Customer accounts, signup, password recovery, MFA and organization membership are not included.

## Implemented API

| Endpoint | Access | Purpose |
|---|---|---|
| `POST /api/v1/auth/token` | Public | Exchange bootstrap operator credentials for a short-lived bearer token |
| `GET /api/v1/auth/me` | Bearer token | Return the authenticated operator identity |
| `GET /health/live` | Public | Process liveness |
| `GET /health/ready` | Public | PostgreSQL readiness |

The bootstrap identity is configured through `PICHO_BOOTSTRAP_EMAIL` and `PICHO_BOOTSTRAP_PASSWORD`. Tokens are signed with HMAC-SHA256 using `PICHO_AUTH_SECRET`, which must contain at least 32 bytes. Tokens expire after one hour. The implementation uses constant-time comparisons for credential and signature checks and fails closed when authentication configuration is missing.

## Required environment

Set these values in the protected runtime environment or the untracked `.env` file:

- `PICHO_BOOTSTRAP_EMAIL`: initial operator email.
- `PICHO_BOOTSTRAP_PASSWORD`: long, unique operator password.
- `PICHO_AUTH_SECRET`: cryptographically random secret of at least 32 bytes.

Generate a secret with:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Never commit real values, include them in support tickets, or expose them in logs. Rotate the bootstrap password and signing secret through a controlled maintenance procedure. Changing the signing secret invalidates existing tokens.

## Example

```bash
curl -sS -X POST http://127.0.0.1:8080/api/v1/auth/token \
  -H 'Content-Type: application/json' \
  -d '{"email":"operator@example.com","password":"REPLACE_ME"}'
```

Use the returned token:

```bash
curl -sS http://127.0.0.1:8080/api/v1/auth/me \
  -H 'Authorization: Bearer YOUR_ACCESS_TOKEN'
```

## Security boundaries and next work

- This is a bootstrap operator identity, not multi-user customer authentication.
- The API must remain behind the private origin boundary; PH-02 does not authorize public exposure.
- TLS termination and Cloudflare Tunnel routing must be configured before public access.
- Production hardening still requires MFA, rate limiting, audit events, secret-manager integration, token revocation/rotation strategy, and a persistent identity store.
- Customer site deployment endpoints must require authorization and must dispatch to a separately isolated provisioner. The API must never mount or access the Docker socket.
- The next engineering milestone is the AI-native deployment API/SDK, built on the shared control plane with explicit authorization, idempotency and auditability.
