"""Real-browser acceptance test for the Picho customer and operator consoles.

Run after migrations against a disposable PostgreSQL database:
    python tests/browser_acceptance.py
The test uses a local SMTP capture server; it does not contact a real mail relay.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from email import message_from_string
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

# The test is launched from the control-plane directory, but Python places
# tests/ at sys.path[0]. Add the application root for the in-process worker import.
CONTROL_PLANE_ROOT = Path(__file__).resolve().parents[1]
if str(CONTROL_PLANE_ROOT) not in sys.path:
    sys.path.insert(0, str(CONTROL_PLANE_ROOT))

import psycopg
from psycopg.rows import dict_row
from aiosmtpd.controller import Controller
from playwright.sync_api import sync_playwright


BASE_URL = "http://127.0.0.1:8765"
OPERATOR_EMAIL = "browser-operator@example.test"
OPERATOR_PASSWORD = "browser-acceptance-password"


class MailCapture:
    def __init__(self) -> None:
        self.messages: list[str] = []

    async def handle_DATA(self, server, session, envelope):
        self.messages.append(envelope.content.decode("utf-8", errors="replace"))
        return "250 Message accepted"


def wait_for_server(process: subprocess.Popen, timeout: float = 30) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Picho server exited early with code {process.returncode}")
        try:
            with urllib.request.urlopen(BASE_URL + "/health/ready", timeout=1) as response:
                if response.status == 200:
                    return
        except Exception:
            time.sleep(0.25)
    raise TimeoutError("Picho control plane did not become ready")


def verification_url(message_text: str) -> str:
    parsed = message_from_string(message_text)
    body = parsed.get_body(preferencelist=("plain",)).get_content() if parsed.is_multipart() else parsed.get_payload(decode=True).decode("utf-8", errors="replace")
    match = re.search(r"https?://[^\s]+/api/v1/customers/verify-email#token=[^\s]+", body)
    if not match:
        raise AssertionError("Verification email did not contain a verification link")
    return match.group(0).rstrip(").,>")


def main() -> int:
    email = f"browser-{os.urandom(5).hex()}@example.test"
    workspace_slug = "browser-" + os.urandom(5).hex()
    site_slug = "browser-site-" + os.urandom(4).hex()
    capture = MailCapture()
    smtp = Controller(capture, hostname="127.0.0.1", port=1025)
    smtp.start()

    with tempfile.TemporaryDirectory(prefix="picho-browser-acceptance-") as temp:
        root = Path(temp)
        env = os.environ.copy()
        env.update({
            "PICHO_BOOTSTRAP_EMAIL": OPERATOR_EMAIL,
            "PICHO_BOOTSTRAP_PASSWORD": OPERATOR_PASSWORD,
            "PICHO_AUTH_SECRET": "picho-browser-acceptance-secret-at-least-32-bytes",
            "PICHO_PUBLIC_BASE_URL": BASE_URL,
            "PICHO_EMAIL_SMTP_HOST": "127.0.0.1",
            "PICHO_EMAIL_SMTP_PORT": "1025",
            "PICHO_EMAIL_SMTP_STARTTLS": "false",
            "PICHO_EMAIL_FROM": "no-reply@example.test",
            "PICHO_ARTIFACT_ROOT": str(root / "artifacts"),
            "PICHO_SITE_ROOT": str(root / "published-sites"),
        })
        # The publication worker is exercised in this process after the browser queues a release.
        os.environ.update({key: env[key] for key in ("PICHO_ARTIFACT_ROOT", "PICHO_SITE_ROOT", "PGHOST", "PGPORT", "PGDATABASE", "PGUSER", "PGPASSWORD") if key in env})
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8765"],
            cwd=Path(__file__).resolve().parents[1],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        tenant_id = None
        try:
            wait_for_server(server)
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                context = browser.new_context()
                customer = context.new_page()
                browser_page_errors: list[str] = []
                browser_console_errors: list[str] = []
                browser_failed_requests: list[str] = []
                browser_requests: list[str] = []
                customer.on("pageerror", lambda error: browser_page_errors.append(str(error)))
                customer.on("console", lambda message: browser_console_errors.append(message.text) if message.type == "error" else None)
                customer.on("requestfailed", lambda request: browser_failed_requests.append(
                    f"{request.method} {request.url}: {request.failure}"
                ))
                customer.on("request", lambda request: browser_requests.append(f"{request.method} {request.url}"))
                customer.add_init_script(
                    """(() => {
                      const originalFetch = window.fetch.bind(window);
                      let mailDomainReads = 0;
                      window.fetch = async (input, init = {}) => {
                        const requestUrl = typeof input === "string" ? input : input.url;
                        const requestMethod = String(init.method || input.method || "GET").toUpperCase();
                        const url = new URL(requestUrl, window.location.href);
                        if (url.pathname === "/api/v1/customer/mail/domains" && requestMethod === "GET") {
                          mailDomainReads += 1;
                          if (mailDomainReads === 2) {
                            await new Promise(resolve => setTimeout(resolve, 2000));
                          }
                        }
                        return originalFetch(input, init);
                      };
                    })();"""
                )
                # Operator-provision the active customer first. Public self-registration is disabled.
                operator = context.new_page()
                operator.goto(BASE_URL, wait_until="networkidle")
                operator.locator("#picho-email").fill(OPERATOR_EMAIL)
                operator.locator("#picho-password").fill(OPERATOR_PASSWORD)
                with operator.expect_response(
                    lambda response: response.url.endswith("/api/v1/auth/login") and response.request.method == "POST",
                    timeout=30000,
                ) as bootstrap_login_info:
                    operator.locator("#picho-login-form button[type=submit]").click()
                if bootstrap_login_info.value.status != 200:
                    raise AssertionError("Browser acceptance operator sign-in failed: " + bootstrap_login_info.value.text())
                operator.get_by_role("heading", name="Overview").wait_for()
                operator.locator('button.nav-item[data-page="customers"]').click()
                operator.locator("#picho-show-customer-create").click()
                operator.locator("#admin-customer-email").fill(email)
                operator.locator("#admin-customer-password").fill("browser-acceptance-password")
                operator.locator("#admin-workspace-name").fill("Browser Acceptance Workspace")
                operator.locator("#admin-workspace-slug").fill(workspace_slug)
                operator.locator("#admin-hosting-plan").select_option("picho-test-shared")
                with operator.expect_response(
                    lambda response: response.url.endswith("/api/v1/admin/customers")
                    and response.request.method == "POST",
                    timeout=30000,
                ) as provisioning_response_info:
                    operator.locator("#picho-admin-customer-form button[type=submit]").click()
                provisioning_response = provisioning_response_info.value
                if provisioning_response.status != 201:
                    raise AssertionError(
                        "Operator customer provisioning failed: HTTP "
                        + str(provisioning_response.status) + " body=" + provisioning_response.text()
                    )
                provisioning_body = provisioning_response.json()
                if provisioning_body.get("status") != "active":
                    raise AssertionError("Operator provisioning did not activate the customer: " + str(provisioning_body))
                operator.locator("#admin-customer-feedback").get_by_text(
                    "Customer workspace is active", exact=False
                ).wait_for(timeout=15000)
                provisioned_row = operator.locator("#picho-admin-list tr").filter(has_text=email)
                provisioned_row.wait_for(timeout=15000)

                customer.goto(BASE_URL, wait_until="networkidle")
                if customer.locator('[data-auth-panel="register"]').count():
                    raise AssertionError("Public customer registration UI must not be present")
                disabled_registration = customer.evaluate("""async () => {
                    const response = await fetch('/api/v1/customers/register', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({})
                    });
                    return {status: response.status, body: await response.json()};
                }""")
                if disabled_registration["status"] != 403:
                    raise AssertionError("Public customer self-registration was not disabled: " + str(disabled_registration))
                customer.locator('[data-auth-panel="reset"]').click()
                customer.locator("#password-reset-email").fill(email)
                customer.locator("#picho-password-reset-request button[type=submit]").click()
                customer.wait_for_function("""() => {
                    const node=document.querySelector('#password-reset-request-feedback');
                    return node && node.textContent.includes('If an eligible account exists');
                }""", timeout=30000)

                customer.goto(BASE_URL, wait_until="networkidle")
                customer.locator("#picho-email").fill(email)
                customer.locator("#picho-password").fill("browser-acceptance-password")
                with customer.expect_response(
                    lambda response: response.url.endswith("/api/v1/auth/login") and response.request.method == "POST",
                    timeout=30000,
                ) as login_response_info:
                    customer.locator("#picho-login-form button[type=submit]").click()
                login_response = login_response_info.value
                try:
                    login_body = login_response.json()
                except Exception:
                    login_body = login_response.text()
                if login_response.status != 200 or login_body.get("role") != "customer":
                    feedback = customer.locator("#picho-login-error").inner_text()
                    raise AssertionError(
                        "Customer login API rejected operator-provisioned account: HTTP "
                        + str(login_response.status) + " body=" + str(login_body)
                        + " UI=" + feedback
                    )
                try:
                    customer.get_by_text("Browser Acceptance Workspace", exact=True).wait_for(timeout=15000)
                    if customer.locator(".mode-switch, [data-mode]").count():
                        raise AssertionError("Authenticated customer header still exposes role-switching buttons")
                    customer.set_viewport_size({"width": 390, "height": 844})
                    customer.wait_for_timeout(150)
                    mobile_layout = customer.evaluate("""() => ({
                        viewport: window.innerWidth,
                        document: document.documentElement.scrollWidth,
                        navDisplay: getComputedStyle(document.querySelector('#navigation')).display
                    })""")
                    if mobile_layout["document"] > mobile_layout["viewport"] or mobile_layout["navDisplay"] != "flex":
                        raise AssertionError("Customer console is not responsive on a 390px viewport: " + str(mobile_layout))
                    customer.set_viewport_size({"width": 1280, "height": 900})
                except Exception as exc:
                    raise AssertionError(
                        "Customer login returned HTTP 200 but the authenticated workspace data did not render; "
                        + "body=" + str(login_body)
                    ) from exc
                customer.locator('button[data-page="security"]').click()
                customer.get_by_text("Multi-factor authentication", exact=True).wait_for(timeout=15000)
                customer.locator("#picho-mfa-panel").get_by_text("Not enabled", exact=False).wait_for(timeout=15000)
                customer.get_by_text("Active sessions", exact=True).wait_for(timeout=15000)
                customer.locator("#picho-sessions-panel").get_by_text("This device", exact=True).wait_for(timeout=15000)

                # Capture the authenticated workspace tenant before lifecycle assertions.
                # The cleanup block also queries this value, but it runs only after the browser flow.
                with psycopg.connect(row_factory=dict_row) as connection:
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT id,hosting_plan_slug FROM picho_tenants WHERE slug=%s", (workspace_slug,))
                        tenant_row = cursor.fetchone()
                if tenant_row is None:
                    raise AssertionError("Authenticated customer workspace has no persisted tenant row")
                if tenant_row["hosting_plan_slug"] != "picho-test-shared":
                    raise AssertionError("Operator provisioning did not assign the selected shared hosting plan: " + str(tenant_row))
                tenant_id = str(tenant_row["id"])
                customer.locator('button[data-page="sites"]').first.click()
                customer.locator("#site-name").fill("Browser Acceptance Site")
                customer.locator("#site-slug").fill(site_slug)
                customer.locator("#picho-site-form button[type=submit]").click()
                customer.locator("#picho-site-feedback").get_by_text("Website project created").wait_for()

                # Exercise customer website metadata editing through the real panel.
                customer.locator("[data-edit-site]").first.wait_for()
                edit_values = iter(("Browser Acceptance Site Updated", site_slug + "-updated", "dedicated"))
                def accept_site_edit(dialog):
                    dialog.accept(next(edit_values))
                customer.on("dialog", accept_site_edit)
                customer.locator("[data-edit-site]").first.click()
                customer.wait_for_function(
                    "() => document.querySelector('#picho-sites-list')?.textContent.includes('Browser Acceptance Site Updated')",
                    timeout=15000,
                )
                customer.remove_listener("dialog", accept_site_edit)
                site_slug = site_slug + "-updated"

                # Create a second empty website to exercise pending-domain reassignment and safe deletion.
                customer.locator("#site-name").fill("Browser Secondary Site")
                customer.locator("#site-slug").fill(site_slug + "-secondary")
                customer.locator("#picho-site-form button[type=submit]").click()
                customer.locator("#picho-site-feedback").get_by_text("Website project created").wait_for()
                customer.locator("#picho-sites-list").get_by_text("Browser Secondary Site", exact=True).wait_for()

                # Verify the exact TXT challenge, clipboard action, pending reassignment, rotation and deletion.
                customer.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=BASE_URL)
                customer.locator('button[data-page="domains"]').first.click()
                customer.locator("#domain-hostname").wait_for()
                test_domain = "www." + workspace_slug + ".example.test"
                customer.locator("#domain-hostname").fill(test_domain)
                if customer.locator("#domain-site").get_attribute("required") is not None:
                    raise AssertionError("Website selection must be optional when registering a domain")
                customer.locator("#picho-domain-form button[type=submit]").click()
                customer.locator("#picho-domain-list").get_by_text(test_domain, exact=True).wait_for()
                domain_row = customer.locator("#picho-domain-list tr").filter(has_text=test_domain)
                if "Not attached" not in domain_row.inner_text():
                    raise AssertionError("New domain was not created independently of a website")
                customer.locator("#picho-domain-list").get_by_text("Type: TXT", exact=False).wait_for()
                customer.locator("#picho-domain-list").get_by_text("_picho-verification." + test_domain, exact=False).wait_for()
                token_node = domain_row.locator("code")
                original_txt_value = token_node.inner_text()
                domain_row.locator("[data-copy-domain-txt]").click()
                customer.locator("#toast").get_by_text("TXT verification value copied.").wait_for()
                if customer.evaluate("() => navigator.clipboard.readText()") != original_txt_value:
                    raise AssertionError("TXT copy control did not copy the exact verification token")
                domain_row.locator("select").select_option(label="Browser Secondary Site")
                reassigned_site_id = domain_row.locator("select").input_value()
                reassigned_domain_id = domain_row.locator("[data-reassign-domain]").get_attribute("data-reassign-domain")
                customer.once("dialog", lambda dialog: dialog.accept())
                with customer.expect_response(
                    lambda response: response.url.endswith("/api/v1/customer/domains/" + reassigned_domain_id)
                    and response.request.method == "PATCH"
                    and response.status == 200,
                    timeout=15000,
                ) as reassignment_response_info, customer.expect_response(
                    lambda response: response.url.endswith("/api/v1/customer/domains")
                    and response.request.method == "GET"
                    and response.status == 200,
                    timeout=15000,
                ) as reassignment_refresh_info:
                    domain_row.locator("[data-reassign-domain]").click()
                reassignment_response = reassignment_response_info.value
                if reassignment_response.json().get("site_id") != reassigned_site_id:
                    raise AssertionError("Domain reassignment API did not persist the selected website")
                reassignment_refresh = reassignment_refresh_info.value
                reassigned_domains = reassignment_refresh.json()
                reassigned_domain = next(
                    (item for item in reassigned_domains if item["hostname"] == test_domain),
                    None,
                )
                if reassigned_domain is None or reassigned_domain["site_id"] != reassigned_site_id:
                    raise AssertionError("Domain list refresh did not show the persisted website association")
                customer.locator("#toast").get_by_text("Domain association updated.").wait_for()

                customer.once("dialog", lambda dialog: dialog.accept())
                with customer.expect_response(
                    lambda response: response.url.endswith("/api/v1/customer/domains/" + reassigned_domain["id"] + "/regenerate-token")
                    and response.request.method == "POST"
                    and response.status == 200,
                    timeout=15000,
                ) as regeneration_response_info, customer.expect_response(
                    lambda response: response.url.endswith("/api/v1/customer/domains")
                    and response.request.method == "GET"
                    and response.status == 200,
                    timeout=15000,
                ) as refreshed_domains_response_info:
                    domain_row.locator("[data-regenerate-domain]").click()
                regeneration_response = regeneration_response_info.value
                rotated_record = regeneration_response.json()
                rotated_txt_value = rotated_record.get("verification_token")
                if not rotated_txt_value or rotated_txt_value == original_txt_value:
                    raise AssertionError("Token regeneration API did not return a new verification token")
                refreshed_domains_response = refreshed_domains_response_info.value
                refreshed_domains = refreshed_domains_response.json()
                refreshed_domain = next(
                    (item for item in refreshed_domains if item["hostname"] == test_domain),
                    None,
                )
                if refreshed_domain is None or refreshed_domain["verification_token"] != rotated_txt_value:
                    raise AssertionError("Database-backed domain list did not persist the rotated verification token")
                customer.locator("#toast").get_by_text("New TXT token generated").wait_for()
                domain_row.locator("code").filter(has_text=rotated_txt_value).wait_for(timeout=15000)
                customer.once("dialog", lambda dialog: dialog.accept())
                customer.locator("[data-delete-domain]").first.click()
                customer.locator("#toast").get_by_text("Pending domain registration deleted").wait_for()

                with customer.expect_response(
                    lambda response: response.url.endswith("/api/v1/customer/sites") and response.request.method == "GET",
                    timeout=30000,
                ) as release_sites_response_info:
                    customer.locator('button[data-page="releases"]').first.click()
                release_sites_response = release_sites_response_info.value
                try:
                    release_sites_body = release_sites_response.json()
                except Exception:
                    release_sites_body = release_sites_response.text()
                if release_sites_response.status != 200 or not release_sites_body:
                    raise AssertionError(
                        "Release screen could not load customer websites: HTTP "
                        + str(release_sites_response.status) + " body=" + str(release_sites_body)
                    )
                try:
                    customer.wait_for_function(
                        "() => { const select = document.querySelector('#release-site'); return !!select && select.options.length > 1; }",
                        timeout=10000,
                    )
                except Exception as exc:
                    selector_text = customer.locator("#release-site").inner_text()
                    raise AssertionError(
                        "Release screen received website API data but did not populate the selector: "
                        + str(release_sites_body) + "; selector=" + selector_text
                    ) from exc
                # Multiple customer websites exist; explicitly target the original site for this release.
                customer.locator("#release-site").select_option(label="Browser Acceptance Site Updated (" + site_slug + ")")
                archive = root / "browser-release.zip"
                with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
                    bundle.writestr("index.html", "<h1>Picho browser acceptance</h1>")
                customer.locator("#release-archive").set_input_files(str(archive))
                customer.locator("#picho-release-form button[type=submit]").click()
                customer.locator("#picho-release-feedback").get_by_text("Archive stored").wait_for()
                customer.locator("[data-publish-release]").first.click()
                customer.locator("#toast").get_by_text("Publication queued").wait_for()

                # Exercise a real publication failure, customer retry, and successful worker completion.
                from app.publishing import claim_publication, complete_publication, extract_release, fail_publication
                for attempt in range(3):
                    job = claim_publication("picho-browser-acceptance-attempt-" + str(attempt + 1))
                    if job is None:
                        raise AssertionError("Browser-triggered publication attempt " + str(attempt + 1) + " was not claimable")
                    fail_publication(job, "simulated_browser_failure")
                customer.locator("#picho-refresh-releases").click()
                retry_button = customer.locator("[data-publish-release]").filter(has_text="Retry publication")
                retry_button.wait_for()
                retry_release_id = retry_button.get_attribute("data-publish-release")
                retry_site_id = customer.locator("#release-site").input_value()
                with customer.expect_response(
                    lambda response: response.url.endswith(
                        "/api/v1/customer/sites/" + retry_site_id + "/releases/" + retry_release_id + "/publish"
                    ) and response.request.method == "POST",
                    timeout=15000,
                ) as retry_publish_response_info:
                    retry_button.click()
                retry_publish_response = retry_publish_response_info.value
                try:
                    retry_publish_body = retry_publish_response.json()
                except Exception:
                    retry_publish_body = retry_publish_response.text()
                if retry_publish_response.status != 200 or retry_publish_body.get("status") != "queued":
                    raise AssertionError(
                        "Customer publication retry API did not queue the release: "
                        f"HTTP {retry_publish_response.status}, body={retry_publish_body!r}"
                    )
                customer.locator("#toast").get_by_text("Publication queued").wait_for()
                with psycopg.connect(row_factory=dict_row) as connection:
                    with connection.cursor() as cursor:
                        cursor.execute(
                            """
                            SELECT j.status AS job_status, j.attempts, j.lease_token,
                                   r.publish_status, j.id AS job_id
                            FROM picho_publication_jobs j
                            JOIN picho_site_releases r ON r.id=j.release_id
                            WHERE j.release_id=%s AND j.tenant_id=%s
                            """,
                            (retry_release_id, tenant_id),
                        )
                        retry_job_state = cursor.fetchone()
                if (
                    retry_job_state is None
                    or retry_job_state["job_status"] != "queued"
                    or retry_job_state["attempts"] != 0
                    or retry_job_state["lease_token"] is not None
                    or retry_job_state["publish_status"] != "queued"
                ):
                    raise AssertionError(
                        "Customer retry API response was queued but persisted publication state is not claimable: "
                        f"{retry_job_state!r}"
                    )
                job = claim_publication("picho-browser-acceptance-retry")
                if job is None:
                    raise AssertionError(
                        "Publication row is queued and claimable in PostgreSQL, but claim_publication returned None: "
                        f"{retry_job_state!r}"
                    )
                if str(job["release_id"]) != retry_release_id:
                    raise AssertionError(
                        "Publication worker claimed a different release than the customer retry: "
                        f"expected {retry_release_id}, got {job['release_id']}"
                    )
                published = extract_release(
                    job["storage_key"], str(job["tenant_id"]), str(job["site_id"]),
                    str(job["release_id"]), job["sha256"],
                )
                if not (published / "index.html").is_file():
                    raise AssertionError("Published static index.html was not created")
                complete_publication(job)
                customer.locator("#picho-refresh-releases").click()
                customer.locator("#picho-release-list").get_by_text("Live", exact=True).first.wait_for()

                # Exercise verified-domain disable, re-verification refresh and disable-before-delete.
                customer.locator('button[data-page="domains"]').first.click()
                customer.locator("#domain-hostname").fill(test_domain)
                customer.locator("#domain-site").select_option(label="Browser Acceptance Site Updated")
                customer.locator("#picho-domain-form button[type=submit]").click()
                customer.locator("#picho-domain-list").get_by_text(test_domain, exact=True).wait_for()
                with psycopg.connect(row_factory=dict_row) as connection:
                    with connection.cursor() as cursor:
                        cursor.execute("UPDATE picho_domains SET status='verified',verified_at=NOW() WHERE hostname=%s", (test_domain,))
                # Leave and re-enter Domains so this assertion is tied to a fresh page load and API read.
                customer.locator('button[data-page="sites"]').first.click()
                customer.locator("#picho-sites-list").wait_for()
                with customer.expect_response(
                    lambda response: response.url.endswith("/api/v1/customer/domains")
                    and response.request.method == "GET"
                    and response.status == 200,
                    timeout=15000,
                ) as verified_domains_response_info:
                    customer.locator('button[data-page="domains"]').first.click()
                verified_domains_response = verified_domains_response_info.value
                verified_domains = verified_domains_response.json()
                verified_record = next(
                    (item for item in verified_domains if item["hostname"] == test_domain),
                    None,
                )
                if verified_record is None or verified_record["status"] != "verified":
                    raise AssertionError("Fresh domain API response did not show the verified database state")
                domain_row = customer.locator("#picho-domain-list tr").filter(has_text=test_domain)
                # Routing is enabled only when the attached website is active and has
                # a published release. Verification alone must never imply live traffic.
                expected_route_state = (
                    "Routing enabled"
                    if verified_record.get("site_id")
                    and verified_record.get("site_status") == "active"
                    and verified_record.get("published_release_id")
                    else "Verified · waiting for an active website release"
                    if verified_record.get("site_id")
                    else "Not attached · no traffic routing"
                )
                domain_row.locator("td").nth(2).get_by_text(expected_route_state, exact=False).wait_for()
                customer.once("dialog", lambda dialog: dialog.accept())
                customer.locator("[data-disable-domain]").click()
                customer.locator("#toast").get_by_text("Domain routing disabled.").wait_for()
                customer.locator("[data-verify-domain]").wait_for()
                # DNS itself is covered with a mocked TXT resolver in the PostgreSQL journey test.
                # This browser response verifies the re-check control and the subsequent UI refresh.
                with psycopg.connect(row_factory=dict_row) as connection:
                    with connection.cursor() as cursor:
                        cursor.execute("UPDATE picho_domains SET status='verified',verified_at=NOW() WHERE hostname=%s", (test_domain,))
                customer.route("**/api/v1/customer/domains/*/verify", lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"id":"browser-verified","hostname":"' + test_domain + '","status":"verified"}'))
                customer.locator("[data-verify-domain]").click()
                customer.locator("#toast").get_by_text("Domain ownership verified.").wait_for()
                customer.unroute("**/api/v1/customer/domains/*/verify")
                # Keep this domain verified until the mail-domain selector has consumed it.

                # The empty secondary website can be deleted; the website with a release remains protected.
                customer.locator('button[data-page="sites"]').first.click()
                secondary_row = customer.locator("#picho-sites-list tr").filter(has_text="Browser Secondary Site")
                customer.once("dialog", lambda dialog: dialog.accept())
                secondary_row.locator("[data-delete-site]").click()
                customer.locator("#toast").get_by_text("Website project deleted.").wait_for()
                customer.locator("#picho-sites-list").get_by_text("Browser Secondary Site", exact=True).wait_for(state="detached")

                # Suspend and reactivate a live website through the customer panel.
                customer.locator('button[data-page="sites"]').first.click()
                customer.locator("[data-suspend-site]").first.wait_for()
                customer.once("dialog", lambda dialog: dialog.accept())
                customer.locator("[data-suspend-site]").first.click()
                customer.locator("#toast").get_by_text("Website suspended").wait_for()
                customer.locator("[data-reactivate-site]").first.wait_for()
                customer.once("dialog", lambda dialog: dialog.accept())
                customer.locator("[data-reactivate-site]").first.click()
                customer.locator("#toast").get_by_text("Website reactivated").wait_for()

                # A website with an immutable release must not be deleted by the customer.
                customer.locator('button[data-page="sites"]').first.click()
                customer.locator("[data-delete-site]").first.wait_for()
                customer.once("dialog", lambda dialog: dialog.accept())
                with customer.expect_response(
                    lambda response: response.url.endswith("/api/v1/customer/sites/" + customer.locator("[data-delete-site]").first.get_attribute("data-delete-site"))
                    and response.request.method == "DELETE",
                    timeout=30000,
                ) as guarded_delete_info:
                    customer.locator("[data-delete-site]").first.click()
                if guarded_delete_info.value.status != 409:
                    raise AssertionError("Website deletion did not reject a site with release dependencies")
                customer.locator("#toast").get_by_text("site_has_domains_releases_or_publication_jobs").wait_for()

                # Exercise the PH-DOMAIN-11 customer NS/TXT connection console and operator inventory.
                customer.locator('button[data-page="domain-connections"]').click()
                customer.locator("#domain-connection-form").wait_for(timeout=15000)
                txt_connection_domain = "txt-" + workspace_slug + ".example.test"
                customer.locator('input[name="dc-type"][value="txt"]').check()
                customer.locator("#dc-hostname").fill(txt_connection_domain)
                if customer.locator("#dc-hostname").input_value() != txt_connection_domain:
                    raise AssertionError("TXT domain hostname was not retained in the registration form")
                try:
                    with customer.expect_response(
                        lambda response: urlsplit(response.url).path == "/api/v1/customer/domain-connections"
                        and response.request.method == "POST",
                        timeout=30000,
                    ) as txt_connection_info:
                        customer.locator("#domain-connection-form").evaluate("(form) => form.requestSubmit()")
                    txt_connection_response = txt_connection_info.value
                except Exception as exc:
                    form_diagnostics = customer.locator("#domain-connection-form").evaluate("""form => ({
                        valid: form.checkValidity(),
                        validationMessage: form.validationMessage,
                        hostname: form.querySelector('#dc-hostname')?.value,
                        connectionType: form.querySelector('input[name="dc-type"]:checked')?.value,
                        submitSeen: window.__pichoDomainSubmitSeen || false,
                        html: form.outerHTML
                    })""")
                    raise AssertionError(
                        "TXT domain registration POST was not observed. "
                        + "form=" + str(form_diagnostics)
                        + " page_errors=" + str(browser_page_errors)
                        + " console_errors=" + str(browser_console_errors)
                        + " failed_requests=" + str(browser_failed_requests)
                        + " recent_requests=" + str(browser_requests[-30:])
                    ) from exc
                if txt_connection_response.status != 201:
                    raise AssertionError("Customer TXT domain connection failed: " + txt_connection_response.text())
                txt_connection = txt_connection_response.json()
                if txt_connection.get("connection_type") != "txt":
                    raise AssertionError("Customer TXT connection returned the wrong DNS mode: " + str(txt_connection))
                txt_row = customer.locator("tr").filter(has_text=txt_connection_domain)
                txt_row.wait_for(timeout=15000)
                txt_row.locator("[data-domain-instructions]").click()
                customer.locator("#domain-detail-panel").get_by_text("_picho-verification." + txt_connection_domain, exact=False).wait_for()
                customer.locator("#domain-detail-panel").get_by_text("picho-verify=", exact=False).wait_for()
                if not txt_row.locator("[data-domain-remove]").count():
                    raise AssertionError("Pending TXT connection did not expose the Remove action")
                customer.once("dialog", lambda dialog: dialog.accept())
                txt_row.locator("[data-domain-remove]").click()
                customer.locator("#toast").get_by_text("Domain registration removed.", exact=False).wait_for()
                customer.locator("tr").filter(has_text=txt_connection_domain).wait_for(state="detached")
                # Re-adding the same hostname must reactivate the preserved row rather than conflict.
                customer.locator("#dc-hostname").fill(txt_connection_domain)
                customer.locator('input[name="dc-type"][value="txt"]').check()
                with customer.expect_response(
                    lambda response: urlsplit(response.url).path == "/api/v1/customer/domain-connections"
                    and response.request.method == "POST",
                    timeout=30000,
                ) as txt_readd_info:
                    customer.locator("#domain-connection-form").evaluate("(form) => form.requestSubmit()")
                txt_readd_response = txt_readd_info.value
                if txt_readd_response.status != 201:
                    raise AssertionError("Removed TXT domain could not be re-added: " + txt_readd_response.text())
                if txt_readd_response.json().get("id") != txt_connection.get("id"):
                    raise AssertionError("Re-added domain did not reuse its preserved connection record")

                ns_connection_domain = "ns-" + workspace_slug + ".example.test"
                customer.locator("#dc-hostname").fill(ns_connection_domain)
                customer.locator('input[name="dc-type"][value="ns"]').check()
                with customer.expect_response(
                    lambda response: response.url.endswith("/api/v1/customer/domain-connections")
                    and response.request.method == "POST",
                    timeout=30000,
                ) as ns_connection_info:
                    customer.locator("#domain-connection-form").evaluate("(form) => form.requestSubmit()")
                ns_connection_response = ns_connection_info.value
                if ns_connection_response.status != 201:
                    raise AssertionError("Customer NS domain connection failed: " + ns_connection_response.text())
                if ns_connection_response.json().get("connection_type") != "ns":
                    raise AssertionError("Customer NS connection returned the wrong DNS mode")
                ns_customer_row = customer.locator("tr").filter(has_text=ns_connection_domain)
                ns_customer_row.wait_for(timeout=15000)
                if not ns_customer_row.locator("[data-domain-provision]").count() and not ns_customer_row.locator("[data-domain-verify-ns]").count():
                    raise AssertionError("Customer NS onboarding did not expose nameserver provisioning or verification")
                if ns_customer_row.locator("[data-domain-records]").count():
                    raise AssertionError("Customer DNS management was exposed before nameserver delegation verification")

                # The operator inventory must show both customer-owned DNS modes without performing provider writes.
                operator.locator('button[data-page="domain-connections"]').click()
                operator.locator("text=" + txt_connection_domain).wait_for(timeout=15000)
                operator.locator("text=" + ns_connection_domain).wait_for(timeout=15000)
                txt_operator_row = operator.locator("tr").filter(has_text=txt_connection_domain)
                ns_operator_row = operator.locator("tr").filter(has_text=ns_connection_domain)
                if "TXT" not in txt_operator_row.inner_text() or "External DNS" not in txt_operator_row.inner_text():
                    raise AssertionError("Operator inventory did not identify TXT-managed external DNS")
                if "NS" not in ns_operator_row.inner_text() or "Provision / retry zone" not in ns_operator_row.inner_text():
                    raise AssertionError("Operator inventory did not expose NS provisioning controls")
                txt_operator_row.locator("[data-admin-diagnostics]").click()
                operator.locator("#admin-domain-detail").get_by_text("DNS change audit", exact=True).wait_for(timeout=15000)

                # Mail activation selector must include only active NS-managed hosting domains.
                # TXT-managed and merely website-verified domains must not appear.
                mail_domain = ns_connection_domain
                with psycopg.connect(row_factory=dict_row) as connection:
                    with connection.cursor() as cursor:
                        cursor.execute(
                            "UPDATE picho_domain_connections SET status='active' WHERE id=%s",
                            (ns_connection_response.json()["id"],),
                        )
                customer.locator('button[data-page="mail"]').click()
                customer.locator("#mail-workspace-domain").wait_for()
                ns_option = customer.locator("#mail-workspace-domain option").filter(has_text=mail_domain)
                if ns_option.count() != 1:
                    raise AssertionError("Active NS-managed domain was not present exactly once in the Mail activation dropdown")
                if customer.locator("#mail-workspace-domain option").filter(has_text=txt_connection_domain).count():
                    raise AssertionError("TXT-managed domain was incorrectly offered for Mail activation")
                if customer.locator("#mail-workspace-domain option").filter(has_text=test_domain).count():
                    raise AssertionError("Website-verified domain without NS management was incorrectly offered for Mail activation")
                # Keep provider integrations isolated in browser acceptance: all provider
                # and Cloudflare DNS publication calls are deterministic and cannot write
                # to external customer DNS or Brevo accounts.
                dkim_calls = []
                dns_calls = []
                brevo_calls = []
                def mock_dkim(route):
                    dkim_calls.append(route.request.method)
                    route.fulfill(status=200, json={"status": "prepared"})
                def mock_dns(route):
                    dns_calls.append(route.request.method)
                    route.fulfill(status=200, json={"status": "published"})
                def mock_brevo(route):
                    brevo_calls.append(route.request.method)
                    route.fulfill(status=200, json={
                        "dns_publication_status": "prepared",
                        "records": {"publication": []},
                    })
                customer.route("**/api/v1/customer/mail/domains/*/dkim", mock_dkim)
                customer.route("**/api/v1/customer/mail/domains/*/dns/propagate", mock_dns)
                customer.route("**/api/v1/customer/mail/domains/*/brevo/register", mock_brevo)
                customer.locator("#mail-workspace-domain").select_option(label=mail_domain)
                with customer.expect_response(
                    lambda response: response.url.endswith("/api/v1/customer/mail/domains")
                    and response.request.method == "GET",
                    timeout=10000,
                ) as delayed_mail_refresh:
                    customer.locator("#mail-workspace-activate").click()
                    customer.locator("#toast").get_by_text(
                        "Domain activated. DKIM key prepared. Cloudflare mail baseline: published. Brevo sender records: prepared.",
                        exact=False,
                    ).wait_for(timeout=15000)
                    if dkim_calls != ["POST"] or dns_calls != ["POST"] or brevo_calls != ["POST"]:
                        raise AssertionError(
                            "Mail activation did not call DKIM, Cloudflare DNS publication and Brevo exactly once: "
                            f"dkim={dkim_calls!r}, dns={dns_calls!r}, brevo={brevo_calls!r}"
                        )
                    customer.locator('button[data-page="deployments"]').click()
                    customer.locator("#picho-deployment-form").wait_for()
                    customer.locator("#picho-project-name").wait_for()
                delayed_mail_refresh.value
                customer.locator("#picho-project-name").wait_for()
                customer.locator("#mail-workspace-domain").wait_for(state="detached")
                customer.locator('button[data-page="deployments"]').click()
                    customer.locator("#picho-deployment-form").wait_for()
                    customer.locator("#picho-project-name").wait_for()
                delayed_mail_refresh.value
                customer.locator("#picho-project-name").wait_for()
                customer.locator("#mail-domain-form").wait_for(state="detached")
                customer.locator('button[data-page="domains"]').click()
                customer.locator("#picho-domain-list").get_by_text(test_domain, exact=True).wait_for()
                customer.once("dialog", lambda dialog: dialog.accept())
                customer.locator("[data-disable-domain]").click()
                customer.locator("#toast").get_by_text("Domain routing disabled.").wait_for()
                customer.once("dialog", lambda dialog: dialog.accept())
                customer.locator("[data-delete-disabled-domain]").click()
                customer.locator("#toast").get_by_text("Disabled domain deleted.").wait_for()

                # Domain management replaces the page content; return to Deployments before exercising its form.
                customer.locator('button[data-page="deployments"]').click()
                customer.locator("#picho-deployment-form").wait_for()

                # Exercise deployment intent edit/cancel/retry in the customer panel.
                customer.locator("#picho-project-name").fill("browser-deploy-intent")
                customer.locator("#picho-repository").fill("https://github.com/example/browser-deploy-intent")
                customer.locator("#picho-branch").fill("main")
                customer.locator("#picho-runtime").select_option("static")
                customer.locator("#picho-plan").select_option("shared")
                customer.locator("#picho-deployment-form button[type=submit]").click()
                customer.locator("#picho-deployment-feedback").get_by_text("Workload execution is not enabled").wait_for()
                deployment_row = customer.locator("#picho-deployment-list tr").filter(has_text="browser-deploy-intent")
                deployment_row.wait_for()
                deployment_id = deployment_row.locator("[data-edit-deployment]").get_attribute("data-edit-deployment")
                edit_values = iter(("browser-deploy-intent-edited", "https://github.com/example/browser-deploy-intent", "release", "node", "dedicated"))
                def accept_deployment_edit(dialog):
                    dialog.accept(next(edit_values))
                customer.on("dialog", accept_deployment_edit)
                deployment_row.locator("[data-edit-deployment]").click()
                customer.locator("#toast").get_by_text("Deployment intent updated").wait_for()
                customer.remove_listener("dialog", accept_deployment_edit)
                deployment_row = customer.locator("#picho-deployment-list tr").filter(has_text="browser-deploy-intent-edited")
                deployment_row.wait_for()
                with customer.expect_response(
                    lambda response: response.url.endswith("/api/v1/deployments/" + deployment_id + "/cancel")
                    and response.request.method == "POST"
                ) as cancel_info:
                    customer.once("dialog", lambda dialog: dialog.accept())
                    deployment_row.locator("[data-cancel-deployment]").click()
                if cancel_info.value.status != 200 or cancel_info.value.json().get("status") != "cancelled":
                    raise AssertionError("Customer deployment intent cancellation did not complete")
                customer.locator("#toast").get_by_text("Deployment intent cancelled").wait_for()

                # Retry is only offered for a failed intent; mark this synthetic intent failed as test setup.
                customer.locator("#picho-project-name").fill("browser-retry-intent")
                customer.locator("#picho-repository").fill("https://github.com/example/browser-retry-intent")
                customer.locator("#picho-deployment-form button[type=submit]").click()
                customer.locator("#picho-deployment-feedback").get_by_text("Workload execution is not enabled").wait_for()
                retry_row = customer.locator("#picho-deployment-list tr").filter(has_text="browser-retry-intent")
                retry_row.wait_for()
                retry_id = retry_row.locator("[data-edit-deployment]").get_attribute("data-edit-deployment")
                with psycopg.connect(row_factory=dict_row) as connection:
                    with connection.cursor() as cursor:
                        cursor.execute(
                            """
                            UPDATE picho_deployments
                            SET status='failed', updated_at=NOW()
                            WHERE id=%s AND request->>'name'='browser-retry-intent'
                            RETURNING status
                            """,
                            (retry_id,),
                        )
                        forced_status = cursor.fetchone()
                        if forced_status is None or forced_status["status"] != "failed":
                            raise AssertionError(f"Could not prepare failed deployment retry fixture: {forced_status!r}")
                with customer.expect_response(
                    lambda response: response.url.endswith("/api/v1/deployments?limit=100")
                    and response.request.method == "GET"
                ) as refreshed_deployments:
                    customer.locator("#picho-refresh-deployments").click()
                refreshed_rows = refreshed_deployments.value.json()
                refreshed_retry = next((row for row in refreshed_rows if str(row.get("id")) == retry_id), None)
                if refreshed_retry is None or refreshed_retry.get("status") != "failed":
                    raise AssertionError(
                        "Deployment list API did not expose the failed retry fixture after refresh: "
                        f"{refreshed_retry!r}"
                    )
                retry_row = customer.locator("#picho-deployment-list tr").filter(has_text="browser-retry-intent")
                retry_row.locator("[data-retry-deployment]").wait_for()
                with customer.expect_response(
                    lambda response: response.url.endswith("/api/v1/deployments/" + retry_id + "/retry")
                    and response.request.method == "POST"
                ) as retry_info:
                    customer.once("dialog", lambda dialog: dialog.accept())
                    retry_row.locator("[data-retry-deployment]").click()
                if retry_info.value.status != 200 or retry_info.value.json().get("status") != "queued":
                    raise AssertionError("Failed deployment intent was not re-queued")
                customer.locator("#toast").get_by_text("Deployment intent re-queued").wait_for()

                # A separate browser session verifies the operator console independently.
                operator = context.new_page()
                operator.goto(BASE_URL, wait_until="networkidle")
                operator.locator("#picho-email").fill(OPERATOR_EMAIL)
                operator.locator("#picho-password").fill(OPERATOR_PASSWORD)
                operator.locator("#picho-login-form button[type=submit]").click()
                operator.get_by_role("heading", name="Overview").wait_for()
                operator.get_by_text(email).wait_for()

                # Exercise the restored operator customer provisioning workflow and account lifecycle.
                provisioned_email = "operator-created-" + os.urandom(5).hex() + "@example.test"
                provisioned_slug = "operator-created-" + os.urandom(5).hex()
                operator.locator('button.nav-item[data-page="customers"]').click()
                operator.locator("#picho-show-customer-create").click()
                operator.locator("#admin-customer-email").fill(provisioned_email)
                operator.locator("#admin-customer-password").fill("operator-created-customer-password")
                operator.locator("#admin-workspace-name").fill("Operator Created Workspace")
                operator.locator("#admin-workspace-slug").fill(provisioned_slug)
                with operator.expect_response(
                    lambda response: response.url.endswith("/api/v1/admin/customers")
                    and response.request.method == "POST",
                    timeout=30000,
                ) as provision_response_info:
                    operator.locator("#picho-admin-customer-form button[type=submit]").click()
                provision_response = provision_response_info.value
                if provision_response.status != 201:
                    raise AssertionError(
                        "Operator customer provisioning failed: HTTP "
                        + str(provision_response.status) + " body=" + provision_response.text()
                    )
                if provision_response.json().get("status") != "active":
                    raise AssertionError("Operator provisioning did not create an active customer account")
                operator.locator("#admin-customer-feedback").get_by_text(
                    "Customer workspace is active", exact=False
                ).wait_for(timeout=15000)
                provisioned_row = operator.locator("#picho-admin-list tr").filter(has_text=provisioned_email)
                provisioned_row.wait_for(timeout=15000)
                operator.once("dialog", lambda dialog: dialog.accept("Browser acceptance suspension test."))
                provisioned_row.locator('[data-admin-customer-status][data-next-status="suspended"]').click()
                operator.locator("#toast").get_by_text("Customer account suspended").wait_for()
                provisioned_row = operator.locator("#picho-admin-list tr").filter(has_text=provisioned_email)
                operator.once("dialog", lambda dialog: dialog.accept("Browser acceptance reactivation test."))
                provisioned_row.locator('[data-admin-customer-status][data-next-status="active"]').click()
                operator.locator("#toast").get_by_text("Customer account active").wait_for()

                # Exercise the operator complaint and alert panels in a real browser.
                operator.locator('button[data-page="mail"]').click()
                operator.locator("#mail-complaint-form").wait_for()
                target = operator.locator("#mail-complaint-target option").nth(1).get_attribute("value")
                if not target or not target.startswith("domain:"):
                    raise AssertionError("Operator mail complaint form did not list the customer's mail domain")
                complaint_summary = "Browser acceptance complaint " + os.urandom(4).hex()
                operator.locator("#mail-complaint-target").select_option(target)
                operator.locator("#mail-complaint-source").select_option("provider_feedback_loop")
                operator.locator("#mail-complaint-category").select_option("spam")
                operator.locator("#mail-complaint-reference").fill("browser-feedback-" + os.urandom(6).hex())
                operator.locator("#mail-complaint-recipient").fill("abuse@" + mail_domain)
                operator.locator("#mail-complaint-summary").fill(complaint_summary)
                operator.locator("#mail-complaint-form button[type=submit]").click()
                complaint_row = operator.locator("tr").filter(has_text=complaint_summary)
                complaint_row.wait_for()
                complaint_id = complaint_row.locator('[data-mail-complaint-status="investigating"]').get_attribute("data-id")
                with operator.expect_response(
                    lambda response: response.request.method == "PATCH"
                    and f"/api/v1/admin/mail/complaints/{complaint_id}" in response.url
                ) as response_info:
                    complaint_row.locator('[data-mail-complaint-status="investigating"]').click()
                response = response_info.value
                if not response.ok or response.json().get("status") != "investigating":
                    raise AssertionError(f"Complaint investigation update failed: HTTP {response.status}, {response.text()}")
                operator.wait_for_function(
                    """summary => Array.from(document.querySelectorAll("tr")).some(
                        row => row.textContent.includes(summary) && row.dataset.mailComplaintRowStatus === "investigating"
                    )""",
                    arg=complaint_summary,
                    timeout=30000,
                )
                operator.once("dialog", lambda dialog: dialog.accept("Reviewed browser acceptance complaint."))
                with operator.expect_response(
                    lambda response: response.request.method == "PATCH"
                    and f"/api/v1/admin/mail/complaints/{complaint_id}" in response.url
                ) as response_info:
                    complaint_row.locator('[data-mail-complaint-status="actioned"]').click()
                response = response_info.value
                if not response.ok or response.json().get("status") != "actioned":
                    raise AssertionError(f"Complaint action update failed: HTTP {response.status}, {response.text()}")
                operator.wait_for_function(
                    """summary => Array.from(document.querySelectorAll("tr")).some(
                        row => row.textContent.includes(summary) && row.dataset.mailComplaintRowStatus === "actioned"
                    )""",
                    arg=complaint_summary,
                    timeout=30000,
                )

                from app.mail_operations import sync_alerts
                alert_key = "mail-provisioning:browser-acceptance-" + os.urandom(5).hex()
                alert_title = "Browser acceptance mail operations alert " + os.urandom(3).hex()
                alert_condition = {
                    "alert_key": alert_key,
                    "severity": "critical",
                    "title": alert_title,
                    "details": "Browser acceptance synthetic queue alert; no customer content.",
                }
                sync_alerts([alert_condition])
                operator.locator('button[data-page="mail"]').click()
                alert_row = operator.locator("tr").filter(has_text=alert_title)
                alert_row.wait_for()
                alert_row.locator("[data-mail-alert-ack]").click()
                alert_row = operator.locator("tr").filter(has_text=alert_title)
                alert_row.get_by_text("acknowledged", exact=False).wait_for()

                sync_alerts([])
                operator.locator('button[data-page="mail"]').click()
                alert_row = operator.locator("tr").filter(has_text=alert_title)
                alert_row.get_by_text("resolved", exact=False).wait_for()

                sync_alerts([alert_condition])
                with psycopg.connect(row_factory=dict_row) as connection:
                    with connection.cursor() as cursor:
                        cursor.execute(
                            "UPDATE picho_mail_ops_alerts SET notification_status='dead' WHERE alert_key=%s",
                            (alert_key,),
                        )
                operator.locator('button[data-page="mail"]').click()
                alert_row = operator.locator("tr").filter(has_text=alert_title)
                alert_row.locator("[data-mail-alert-retry]").click()
                alert_row = operator.locator("tr").filter(has_text=alert_title)
                alert_row.get_by_text("pending", exact=False).wait_for()

                operator.locator("#picho-logout").click()
                operator.locator("#picho-login-form").wait_for(timeout=15000)
                print("Picho browser acceptance passed: disabled public registration, operator-provisioned active customer, shared customer/operator login, hosting plan assignment, operator customer provisioning and account lifecycle, login/logout, website edit/delete/suspend/reactivate, domain TXT copy/reassignment/regeneration/verification/disable/delete, publication failure/retry/rollback, deployment intent edit/cancel/retry, operator visibility, mail complaint triage, and alert lifecycle.")
                browser.close()
        finally:
            try:
                with psycopg.connect(row_factory=dict_row) as connection:
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT id FROM picho_tenants WHERE slug=%s", (workspace_slug,))
                        row = cursor.fetchone()
                        if row:
                            tenant_id = row["id"]
                        if tenant_id:
                            cursor.execute("DELETE FROM picho_tenants WHERE id=%s", (tenant_id,))
                        cursor.execute("DELETE FROM picho_customers WHERE email=%s", (email,))
            except Exception:
                pass
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=5)
            smtp.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
