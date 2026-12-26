# Picho Cloudflare Email Routing Worker

This Worker transfers inbound messages from Cloudflare Email Routing to the
Picho mail ingress endpoint over HTTPS. Picho then hands the message to
Postfix on the private Docker mail network; Postfix validates the recipient
against its tenant-provisioned virtual mailbox maps and Dovecot stores it.

## Configure

1. Deploy Picho with `PICHO_MAIL_INGRESS_SECRET` set to a random secret of at
   least 32 characters. Set `PICHO_MAIL_INGRESS_URL` in the Worker to
   `https://<Picho-public-host>/__picho/mail-ingress/v1/inbound`.
2. Set the same secret in the Worker:
   `npx wrangler secret put PICHO_INGRESS_SECRET`.
3. Set the URL as a Worker variable:
   `npx wrangler secret put PICHO_INGRESS_URL`.
4. Deploy from this directory with `npx wrangler deploy`.
5. In Cloudflare Email Routing, create a rule for the intended customer
   recipient pattern and select this Worker. Do not enable a catch-all until
   existing MX records and mail routing have been deliberately migrated.
6. Test with a provisioned mailbox and verify the message in Roundcube and
   over IMAPS.

The Worker and ingress use a timestamped HMAC-SHA256 signature. The ingress
accepts no unsigned requests, rejects stale requests, limits message size,
deduplicates redeliveries by Message-ID scoped to the envelope recipient (and does not hash raw MIME when Message-ID is absent), and submits only to the internal Postfix
listener. Unknown recipients are rejected by Postfix. The Worker must be
allowed to retry on a non-2xx response.

## Important

Cloudflare Email Routing requires Cloudflare DNS and cannot be layered on top
of another provider's active MX records without a planned migration. Cloudflare
Email Routing is the SMTP receiver/gateway in this design; Cloudflare Email
Sending is a separate outbound product. This Worker does not forward messages
to personal inboxes.
