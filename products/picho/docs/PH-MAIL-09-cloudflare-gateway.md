# PH-MAIL-09 — Cloudflare SMTP gateway integration

## Implemented in the repository

- Postfix already supports an authenticated SMTP smarthost. The deploy example now selects Cloudflare Email Sending at `smtp.mx.cloudflare.net:465`, implicit TLS, SMTP username `api_token`, and a provider-issued Email Sending API token as the password.
- A dedicated `mail-ingress` service accepts only timestamped HMAC-SHA256 requests from the Cloudflare Email Routing Worker.
- The ingress service submits the original RFC 5322 message to Postfix over the private Docker mail network. Postfix remains authoritative for recipient/domain acceptance and hands accepted mail to Dovecot over LMTP.
- Caddy exposes only `/__picho/mail-ingress/v1/inbound` over HTTPS. Caddy and the ingress service share a dedicated internal network; the ingress service separately joins the private mail network to reach Postfix.
- The ingress rejects invalid/stale signatures, invalid envelope addresses, empty/oversized messages, and temporary SMTP failures. It stores recipient-scoped Message-ID fingerprints in a dedicated persistent volume to suppress normal Cloudflare redeliveries; messages without a Message-ID are not deduplicated. As with any SMTP-to-database bridge, a process crash after Postfix accepts a message but before the deduplication record commits can still cause a duplicate on retry.
- Worker source and Wrangler configuration live in `products/picho/deploy/cloudflare-mail-worker`.

## Required Cloudflare account setup

1. Enable Email Sending in the Cloudflare account.
2. Onboard each sender domain under Email Service > Email Sending. This is a prerequisite for outbound relay. Cloudflare adds its bounce-domain SPF/DKIM records and preserves an existing DMARC record.
3. Create a Cloudflare API token scoped to Email Sending: Edit. Treat it as a high-impact sending credential.
4. Enable Email Routing for the inbound recipient domain and configure a rule that sends the intended customer recipient patterns to the Picho Worker.
5. Do not migrate a domain's MX records until the current provider and canonical domain have been confirmed. Email Routing onboarding conflicts with non-Cloudflare MX records.

## Configure Picho secrets

Set these values in the VM's protected `products/picho/deploy/.env` file. Never commit them:

```dotenv
PICHO_POSTFIX_RELAY_HOST=smtp.mx.cloudflare.net
PICHO_POSTFIX_RELAY_PORT=465
PICHO_POSTFIX_RELAY_MODE=tls
PICHO_POSTFIX_RELAY_USERNAME=api_token
PICHO_POSTFIX_RELAY_PASSWORD=<Cloudflare Email Sending API token>
PICHO_MAIL_INGRESS_SECRET=<independent random secret, at least 32 characters>
```

Generate the ingress secret independently from the provisioning token. Do not reuse Cloudflare's SMTP token as the ingress HMAC secret.

## Deploy the Worker

From `products/picho/deploy/cloudflare-mail-worker`:

```bash
npx wrangler secret put PICHO_INGRESS_SECRET
npx wrangler secret put PICHO_INGRESS_URL
npx wrangler deploy
```

Set `PICHO_INGRESS_SECRET` to the exact value configured on the VM. Set `PICHO_INGRESS_URL` to:

```
https://<Picho-public-host>/__picho/mail-ingress/v1/inbound
```

Then configure Cloudflare Email Routing rules to target `picho-mail-ingress`. Start with one explicitly provisioned test address; do not enable a catch-all rule initially.

## Release and acceptance gates

- CI must pass control-plane ingress tests, JavaScript syntax validation, Compose validation, and Caddy configuration validation.
- The VM must receive the new immutable image and start `mail-ingress` under the mail profile.
- Cloudflare Email Sending must accept a test message from an onboarded sender domain. Confirm a Cloudflare Message-ID and delivery status.
- An external sender must reach a provisioned Picho mailbox through Email Routing; verify it appears in Roundcube and IMAPS.
- Verify invalid recipient rejection, HMAC rejection, stale timestamp rejection, duplicate delivery suppression, SMTP retry behavior, DKIM/SPF/DMARC alignment, and backup/restore of mailbox and ingress state.
- Keep `PICHO_MAIL_SERVICE_ENABLED=false` and `PICHO_MAIL_INBOUND_READY=false` until those acceptance checks pass and the operator approves customer activation.

## Current domain constraint

The previously observed domain-zone mismatch (`aspire.co.in` versus `apsire.co.in`) and existing Forward Email MX records must be resolved before changing DNS. This implementation intentionally makes no DNS changes and does not automatically overwrite existing customer DNS records.
