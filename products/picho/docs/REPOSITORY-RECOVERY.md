# Picho repository recovery and reconciliation

## Canonical ownership

Picho is an independent product. Its canonical repository is `purple-idiot/Picho`. Purple Idiot remains a separate engineering platform; Picho source development must not depend on the monorepo copy.

## Imported source

The consolidated product source was imported from `purple-idiot/purpleidiot`, branch `feature/picho-hosting`, commit `c23e1333e1ed6147ae2c383ec516f3be1c2ddb4c`.

The recovery import brought across 157 Picho product, workflow and Python SDK files. The standalone repository's prior files were compared path-by-path:
- 2 files were identical.
- 14 paths differed; the monorepo implementation is active at those paths.
- 141 source files were absent from the standalone repository and have been added.

The 14 previous standalone versions are retained at `recovery/standalone-original/` for audit and selective reuse.

## Active implementation

- API/control plane: `products/picho/control-plane/app/main.py` and the modular `app/` modules.
- Operator and customer console: `products/picho/control-plane/console/`.
- Static publication: `app.publishing` and the `publisher` Compose service.
- Mail services and configs: Postfix, Dovecot, Rspamd, Roundcube and their adapters/workers under `products/picho/deploy/`.
- Python client SDK: `sdks/python/picho-hosting/`.
- Deployment and operational backups: the current Compose/Caddy/Nginx configuration plus the standalone `deploy/ops/`, `deploy/systemd/` and `deploy/OPERATIONS.md` assets. These useful operator assets remain active.

## Legacy standalone v0.4 material

The earlier standalone implementation used a different control-plane shape and database model. Its monolithic API, database bootstrap, migration runner, eight old schema migrations, old API/schema tests, and earlier publisher/worker/web UI are not mixed into the active application. They have been retained under:

`products/picho/legacy/standalone-v0.4/`

This is an archive, not an active runtime path. In particular, do not run the archived `app/migrate.py` against the current database: it applies the older `picho.*` schema migration set, whereas the active PH migration sequence creates and updates the current `picho_*` tables used by the modular application.

## Active migration contract

The active, operator-controlled migration sequence is:
`001_deployments.sql` through `025_domain_recovery_audit.sql`.

The API and Compose stack do not auto-apply schema migrations. Operators apply the active migration sequence using the documented procedure in the product README. Migrations 007 and 022 require explicit psql variables for the origin and mail-auth database passwords. The CI migration job now includes migration 025 as well.

Do not mix the archived standalone v0.4 migrations with the active PH migration sequence.

## CI findings and correction

The first recovery PR run reported:
- Compose validation: passed.
- SDK import: passed.
- PostgreSQL migration/integration validation: passed.
- Control-plane unit suite: failed because six old standalone test modules imported the removed monolithic API symbols or invoked the archived migration runner.

Those incompatible legacy test modules, together with the old migration runner and migration files, have been moved into the legacy archive. The next PR run is the acceptance check for this reconciliation.

## Safety boundary

This recovery changes only the Picho recovery branch and its draft pull request. It does not modify either repository's `main` branch and does not deploy to the VM or change production services.
