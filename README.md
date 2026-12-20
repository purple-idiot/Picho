# Picho Hosting

Independent hosting platform by Purple Idiot Technologies.

## Repository workflow

- `main` contains accepted, deployable Picho releases.
- `feature/*` branches contain active development.
- Feature work is tested before merge to `main`.
- Production deployment is triggered only from approved `main` releases after deployment safeguards are configured.

## Initial foundation

The PH-01 VPS hosting foundation is being transferred into this repository. See `products/picho/` for architecture and implementation documentation.
