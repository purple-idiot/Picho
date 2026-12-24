# Picho Hosting — PH-09 Secure Public Hosting

**Status:** Secure edge implementation foundation  
**Deployment:** Not performed  
**DNS automation / Cloudflare Tunnel:** Not implemented in this phase

## Architecture

- Caddy is the public edge and terminates HTTPS on ports 80/443.
- Caddy proxies HTTP and HTTPS traffic to the existing Nginx router. Nginx retains the established split: the control-plane API is the default host, while customer hostnames route to the isolated static origin.
- Nginx redirects customer-domain HTTP requests to HTTPS based on the original scheme forwarded by Caddy. The default IP/localhost control-plane route remains available over HTTP for loopback administration.
- Caddy stores ACME certificates and runtime state in dedicated persistent volumes. It obtains and renews certificates automatically.
- Customer hostnames use Caddy On-Demand TLS. Before requesting a certificate, Caddy calls the private static-origin authorization endpoint.
- The authorization endpoint normalizes the requested hostname and performs an indexed database lookup. It returns success only when the hostname is verified and its associated site has an active published release. Unknown, pending, disabled, and unpublished domains are denied.
- The authorization endpoint is reachable only over the private Docker origin network; it is not routed through the public Nginx edge.

## Network and service boundaries

- Only Caddy publishes public ports 80/TCP, 443/TCP and 443/UDP.
- Nginx exposes the operator/control-plane listener on host loopback 127.0.0.1:8080 only. Its public port-80 default host returns 404; custom domains are routed to the static origin.
- Caddy and Nginx share a dedicated front network. Caddy does not share the control-plane API network, so it cannot directly reach the API container.
- The static origin has no published host port. Caddy reaches its TLS authorization endpoint over the internal origin network.
- PostgreSQL remains on the internal data network. The origin continues using its restricted read-only database identity and read-only static-site volume.
- Caddy runs with a read-only container root, dedicated persistent data/config volumes, dropped capabilities except NET_BIND_SERVICE, and no-new-privileges.

## Operator configuration

Set a real ACME contact address in deploy/.env:

    ACME_EMAIL=ops@example.com
    PICHO_PUBLIC_HTTP_BIND=127.0.0.1

The default host binding is loopback. This keeps the edge private until the operator deliberately opens public ingress. To publish it on all interfaces, set PICHO_PUBLIC_HTTP_BIND=0.0.0.0 and configure the host firewall/security list to allow inbound TCP 80 and TCP 443. UDP 443 is optional and enables HTTP/3.

Before enabling public ingress:

1. Point each customer hostname to the VPS public IPv4 address with an A record, or to the configured public hostname with a CNAME.
2. Publish an AAAA record only when IPv6 is correctly routed to this VPS.
3. Complete Picho's DNS TXT ownership verification for the hostname.
4. Publish a release for the associated site.
5. Open inbound TCP 80/443 (and optionally UDP 443) at both the VPS firewall and cloud network security layer.
6. Confirm the ACME contact email is valid and the VPS clock is synchronized.

The first HTTPS request for an eligible hostname triggers certificate issuance. Initial issuance may take several seconds. Caddy persists certificates and handles renewal automatically. HTTP requests for customer domains are redirected to HTTPS; loopback/IP access to the control-plane default host remains HTTP.

## Security constraints

- Caddy On-Demand TLS is guarded by the private authorization endpoint. Do not replace it with an unconditional 200 response.
- Certificate authorization requires both a verified domain record and a published active release.
- The authorization path performs no DNS lookups; DNS propagation and routing are operator/customer prerequisites, not part of the certificate permission check.
- HSTS is emitted on HTTPS responses with a one-year max-age. includeSubDomains and preload are intentionally not enabled because not every customer controls or serves every subdomain.
- No customer content is executed. The origin remains static-file-only.
- No Cloudflare API token, DNS automation, Cloudflare proxy integration, or Cloudflare Tunnel is configured in this milestone.

## Validation

CI validates the Compose model, Nginx syntax, Caddyfile syntax, control-plane tests, SDK import and database migrations. These checks do not obtain a live public certificate or prove DNS/firewall reachability. A controlled public-domain smoke test is still required before launch.

## Remaining before production launch

- Cloudflare DNS/Tunnel integration and documented customer DNS onboarding.
- End-to-end certificate issuance, renewal and failure-recovery smoke tests on a controlled domain.
- Domain lifecycle handling for certificate revocation/cleanup after domain removal or disablement.
- Host-level firewall automation and public ingress health checks.
- Customer email verification, MFA, account recovery, abuse controls, quotas, backups/restore, monitoring, alerting and billing.
- Independent security review and operational runbooks.
