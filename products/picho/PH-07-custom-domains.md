# Picho Hosting — PH-07 Custom Domain Ownership Verification

**Status:** Domain registration and DNS ownership verification foundation  
**Routing/TLS:** Not enabled. Verification does not change DNS or serve traffic.

## Delivered

- A customer can register a custom hostname independently of website creation; website association is optional and can be added later within the same tenant.
- Hostnames are normalized to lowercase IDNA ASCII and validated as DNS names.
- Picho creates a unique TXT challenge value.
- The customer publishes the value at _picho-verification.<hostname>.
- The verify action performs a DNS TXT lookup and records verified status only when the exact challenge value is present.
- Customer domain listing and verification are scoped to the authenticated tenant.
- Pending domain registrations can be deleted by their owning customer; verified registrations cannot be customer-deleted.
- A pending domain can receive a freshly generated TXT challenge token when the original DNS value was entered incorrectly.
- Operators can delete pending domains; deleting a verified domain requires an explicit force flag.
- Duplicate hostnames are rejected globally.

## API

| Method | Endpoint | Purpose |
|---|---|---|
| POST | /api/v1/customer/domains | Register hostname, optionally associating an existing customer website |
| GET | /api/v1/customer/domains | List tenant-owned domains |
| POST | /api/v1/customer/domains/{domain_id}/verify | Check DNS TXT ownership challenge |
| POST | /api/v1/customer/domains/{domain_id}/regenerate-token | Rotate a pending domain TXT challenge |
| DELETE | /api/v1/customer/domains/{domain_id} | Delete a pending domain owned by the customer |
| DELETE | /api/v1/admin/domains/{domain_id} | Operator deletion; `?force=true` is required for verified domains |

The registration response includes the TXT record name and value. The customer must create the record with their DNS provider and then request verification.

## Not included

This milestone does not automate DNS provider changes, nameserver delegation, CNAME/A records, TLS certificates, Cloudflare integration, domain routing or production traffic activation. A verified domain proves DNS control only; it does not mean the website is live.

## Verification

Migration 005 creates the domain registry. API tests cover domain normalization, invalid hostnames, customer authentication, tenant-scoped create/verify, pending-token regeneration and pending-domain deletion. CI applies migrations 001–005 and runs the API, JavaScript syntax, SDK and Compose checks.
