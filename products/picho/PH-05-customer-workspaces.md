# Picho Hosting — PH-05 Customer Identity and Workspace Foundation

**Status:** MVP API and console integration foundation  
**Provisioning:** Disabled. Website records are metadata only; no customer code is built or hosted.

## Scope delivered

- Customer registration creates a customer identity, a tenant workspace and an owner membership in one PostgreSQL transaction.
- Customer passwords are stored as salted PBKDF2-HMAC-SHA256 verifiers; plaintext passwords are not persisted.
- Customer sign-in issues a short-lived HMAC-signed bearer token containing the tenant ID.
- Customer site create/list endpoints are scoped to the tenant claim in the verified token.
- Deployment intent create/list/read operations use the customer tenant ID for customer sessions and the operator principal for the bootstrap operator.
- Operator-only reporting endpoints list customers, tenants, website project records and deployment intents.
- Console supports operator sign-in, customer registration/sign-in, customer website project creation, and live operator/customer lists.
- Migration 003 creates customer, tenant, membership and site tables.

## API

| Method | Endpoint | Access | Purpose |
|---|---|---|---|
| POST | /api/v1/customers/register | Public MVP | Create customer and initial workspace |
| POST | /api/v1/customers/token | Public | Customer credential exchange |
| GET | /api/v1/customer/sites | Customer | List own tenant's website projects |
| POST | /api/v1/customer/sites | Customer | Create a website project |
| GET | /api/v1/admin/summary | Operator | Platform counts |
| GET | /api/v1/admin/customers | Operator | Customer list |
| GET | /api/v1/admin/tenants | Operator | Tenant list |
| GET | /api/v1/admin/sites | Operator | Website project list |
| GET | /api/v1/admin/deployments | Operator | Cross-tenant deployment-intent list |

Customer registration accepts email, a password of at least 12 characters, workspace name and a lowercase workspace slug. Site creation accepts a display name, lowercase slug and shared/dedicated plan.

## Trust and launch limitations

This milestone is not a public production signup system. It does not yet implement email verification, MFA, password reset, login throttling, bot/abuse protection, account recovery, invitations or billing. Registration must remain behind controlled early-access access until these controls are delivered.

The current token is a bearer token held in browser session storage. It expires after one hour. There is no refresh-token or server-side revocation mechanism yet.

A created website is a project record. PH-06 adds tenant-scoped ZIP archive storage and release selection, but does not extract or serve archives. Domain verification, DNS automation, build execution, static release serving and rollback to a live origin remain future work. A deployment intent marked queued is not a live website.

## Verification

CI validates migrations 001–004 against PostgreSQL, runs the control-plane tests, checks console JavaScript syntax and validates Docker Compose. No production deployment or main-branch merge is part of this milestone.
