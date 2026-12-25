# Picho CI/CD operations

## Pipeline

The Picho workflow in `.github/workflows/picho-ph01.yml` is the required continuous-integration gate. It runs the control-plane suite, JavaScript syntax checks, Compose and mail-image validation, PostgreSQL migration re-application, database integration tests, browser acceptance, and SDK import checks.

After all four verification jobs pass on `feature/picho-hosting`, the workflow builds and publishes four commit-tagged images to GHCR:

- `ghcr.io/purple-idiot/picho-control-plane:<commit-sha>`
- `ghcr.io/purple-idiot/picho-mail-adapter:<commit-sha>`
- `ghcr.io/purple-idiot/picho-postfix:<commit-sha>`
- `ghcr.io/purple-idiot/picho-dovecot:<commit-sha>`

The mutable `feature-picho-hosting` tag is for convenience only. Deployments must use the full 40-character commit SHA through `PICHO_IMAGE_TAG`.

## VM deployment

Deployment is request-driven and approval-gated through `.github/workflows/picho-deploy.yml`. To request a deployment, create or update `products/picho/deploy/DEPLOY-REQUEST` on `feature/picho-hosting`. This path is intentionally excluded from application code; its push triggers the deployment workflow. The normal CI workflow also runs for this path because it is under `products/picho/**`.

The deployment workflow waits for the CI and image-publication run for that exact commit to complete successfully. It then enters the GitHub Environment approval gate and deploys the exact commit SHA. The workflow is deliberately not triggered by `workflow_dispatch`, because GitHub requires manually dispatched workflows to exist on the repository default branch; Picho keeps `main` untouched.

Create a GitHub Environment named `picho-vm` and configure required reviewers before enabling deployment. Add these environment secrets:

- `PICHO_VM_HOST`: VM public IP or DNS hostname.
- `PICHO_VM_USER`: SSH account used for deployment.
- `PICHO_VM_SSH_KEY`: private key authorized for that account.
- `PICHO_VM_KNOWN_HOSTS`: previously verified SSH host-key line(s), not output blindly trusted from an unverified scan.
- `PICHO_VM_SSH_PORT`: optional SSH port; defaults to 22.

The VM must already have the Picho repository cloned at `~/Picho`, on a clean `feature/picho-hosting` working tree, and the deployment environment file at `products/picho/deploy/.env` with mode `0600`. The VM account needs Docker Engine, the Compose plugin, Git, curl, PostgreSQL client utilities inside the DB container, and permission to run Docker.

## GHCR package access

The VM deployment script pulls images without sending registry credentials through the deployment workflow. Therefore, make the four Picho GHCR packages public after their first successful publication, or configure a secure VM-side GHCR credential with read-only `read:packages` access before requesting deployment. Do not put a registry token in the repository or paste it into chat.

## Deployment behavior

`products/picho/deploy/ops/deploy-release.sh <commit-sha>`:

1. Requires the clean VM checkout to be on `feature/picho-hosting`.
2. Fetches the branch and refuses deployment unless its head exactly matches the requested commit.
3. Validates the existing VM `.env` and Compose configuration.
4. Pulls commit-pinned control-plane images.
5. Creates a timestamped PostgreSQL custom-format backup, verifies its archive structure and SHA-256 checksum.
6. Applies checksum-tracked migrations.
7. Starts services with `--no-build`, preserving named volumes and the existing environment file.
8. Waits for database, API, origin and Nginx health and checks the local API health route.

It does not run `docker compose down`, delete volumes, reset the database, or overwrite `.env`. A failed deployment stops and reports logs; database rollback is deliberately not automatic because migrations may not be reversible. Preserve the pre-deployment dump and assess schema compatibility before any manual rollback.

## First-time setup checklist

- [ ] CI workflow passes on the current feature branch head.
- [ ] Four GHCR images are published for that exact SHA.
- [ ] GHCR packages are public or VM-side read-only registry authentication is configured.
- [ ] GitHub Environment `picho-vm` has required reviewers and the five deployment secrets above.
- [ ] VM repository checkout is clean and on `feature/picho-hosting`.
- [ ] VM `.env` is present, valid and mode `0600`.
- [ ] VM has enough free disk space for image pulls and database backup.
- [ ] Deployment request is made by creating/updating `products/picho/deploy/DEPLOY-REQUEST` on the feature branch.
- [ ] Deployment is approved and followed by runtime acceptance testing.

CI success is not the same as production acceptance. Customer-facing use remains gated on live authentication, tenant isolation, website publishing, support and mail verification.
