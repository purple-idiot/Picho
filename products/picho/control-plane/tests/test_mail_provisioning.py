import base64, hashlib, hmac, json, os, unittest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from unittest.mock import patch
from app.mail_provisioning import ACTIONS, adapter_request, delete_resource_was_never_provisioned

class MailProvisionerAdapterTests(unittest.TestCase):
    def test_domain_delete_is_not_an_adapter_action(self):
        self.assertNotIn("domain_delete", ACTIONS)

    def test_every_lifecycle_action_has_an_explicit_adapter_route(self):
        self.assertEqual(set(ACTIONS), {
            "mailbox_create","mailbox_password_change","mailbox_quota_change",
            "mailbox_suspend","mailbox_reactivate","mailbox_delete","alias_create","alias_delete","domain_dkim_configure"})

    def test_delete_is_skipped_when_create_failed_before_adapter_configuration(self):
        class Cursor:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def execute(self, query, params): self.query, self.params = query, params
            def fetchone(self): return {"id": "create-job-1", "status": "dead", "last_error_code": "mail_provisioner_not_configured"}

        class Database:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def cursor(self): return Cursor()

        job = {"tenant_id": "tenant-1", "resource_id": "resource-1"}
        with patch.dict(os.environ, {"PICHO_MAIL_PROVISIONER_URL": "",
                                     "PICHO_MAIL_PROVISIONER_TOKEN": ""}), \
             patch("app.mail_provisioning.connect", return_value=Database()):
            self.assertTrue(delete_resource_was_never_provisioned(job, "mailbox_create"))
            self.assertTrue(delete_resource_was_never_provisioned(job, "alias_create"))

    def test_delete_is_not_skipped_after_create_may_have_reached_adapter(self):
        class Cursor:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def execute(self, query, params): self.query, self.params = query, params
            def fetchone(self): return {"id": "create-job-1", "status": "dead", "last_error_code": "mail_provisioner_http_503"}

        class Database:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def cursor(self): return Cursor()

        job = {"tenant_id": "tenant-1", "resource_id": "resource-1"}
        with patch.dict(os.environ, {"PICHO_MAIL_PROVISIONER_URL": "",
                                     "PICHO_MAIL_PROVISIONER_TOKEN": ""}), \
             patch("app.mail_provisioning.connect", return_value=Database()):
            self.assertFalse(delete_resource_was_never_provisioned(job, "mailbox_create"))

    def test_adapter_fails_closed_when_not_configured(self):
        with patch.dict(os.environ, {"PICHO_MAIL_PROVISIONER_URL":"","PICHO_MAIL_PROVISIONER_TOKEN":""}):
            with self.assertRaisesRegex(RuntimeError,"mail_provisioner_not_configured"):
                adapter_request({"action":"mailbox_create","resource_id":"00000000-0000-0000-0000-000000000001",
                    "payload":{},"idempotency_key":"mail-test"})

    def test_dkim_private_key_is_decrypted_only_for_adapter_payload(self):
        import app.mail_provisioning as module
        key=b"k"*32
        nonce=b"n"*12
        encrypted=AESGCM(key).encrypt(nonce,b"PRIVATE KEY PEM",b"example.test")
        class Response:
            status=202
            def __enter__(self): return self
            def __exit__(self,*args): return False
            def read(self,n): return b"accepted"
        captured={}
        def fake_open(request,timeout):
            captured["body"]=request.data
            return Response()
        job={"action":"domain_dkim_configure","resource_id":"00000000-0000-0000-0000-000000000001",
             "idempotency_key":"dkim-test","payload":{"domain_name":"example.test","selector":"picho",
             "public_key":"PUBLIC","private_key_nonce":base64.b64encode(nonce).decode(),
             "private_key_ciphertext":base64.b64encode(encrypted).decode()}}
        encoded=base64.urlsafe_b64encode(key).decode()
        with patch.dict(os.environ,{"PICHO_MAIL_PROVISIONER_URL":"http://mail-adapter:8443",
            "PICHO_MAIL_PROVISIONER_TOKEN":"unit-test-secret-at-least-32-bytes","PICHO_MAIL_DKIM_ENCRYPTION_KEY":encoded}):
            with patch.object(module.urllib.request,"urlopen",side_effect=fake_open):
                adapter_request(job)
        payload=json.loads(captured["body"])
        self.assertEqual(payload["private_key_pem"],"PRIVATE KEY PEM")
        self.assertNotIn("private_key_ciphertext",payload)
        self.assertNotIn("private_key_nonce",payload)

    def test_adapter_sends_idempotency_and_hmac_headers(self):
        import app.mail_provisioning as module
        class Response:
            status=202
            def __enter__(self): return self
            def __exit__(self,*args): return False
            def read(self,n): return b"accepted"
        captured={}
        def fake_open(request,timeout):
            captured["url"]=request.full_url
            captured["headers"]={k.lower():v for k,v in request.header_items()}
            captured["body"]=request.data
            captured["timeout"]=timeout
            return Response()
        job={"action":"mailbox_create","resource_id":"00000000-0000-0000-0000-000000000001",
             "payload":{"email":"info@example.test","quota_bytes":10485760},
             "idempotency_key":"mail-test-1"}
        with patch.dict(os.environ,{"PICHO_MAIL_PROVISIONER_URL":"http://mail-adapter:8443",
                                    "PICHO_MAIL_PROVISIONER_TOKEN":"unit-test-secret-at-least-32-bytes"}):
            with patch.object(module.urllib.request,"urlopen",side_effect=fake_open):
                adapter_request(job)
        self.assertEqual(captured["url"],"http://mail-adapter:8443/v1/mailboxes")
        self.assertEqual(captured["headers"]["idempotency-key"],"mail-test-1")
        self.assertEqual(captured["timeout"],15)
        timestamp=captured["headers"]["x-picho-timestamp"]
        expected=hmac.new(b"unit-test-secret-at-least-32-bytes",timestamp.encode()+b"\nPOST\n/v1/mailboxes\n"+captured["body"],hashlib.sha256).hexdigest()
        self.assertEqual(captured["headers"]["x-picho-signature"],expected)
        self.assertEqual(json.loads(captured["body"]),job["payload"])

    def test_adapter_rejects_public_or_customer_domain_endpoints(self):
        for endpoint in ("https://mail-adapter.example.test", "http://mail-adapter.apsire.co.in:8443",
                         "http://10.0.0.4:8443", "http://other-service:8443"):
            with self.subTest(endpoint=endpoint), patch.dict(os.environ, {
                "PICHO_MAIL_PROVISIONER_URL": endpoint,
                "PICHO_MAIL_PROVISIONER_TOKEN":"unit-test-secret-at-least-32-bytes"
            }):
                with self.assertRaisesRegex(RuntimeError,"mail_provisioner_url_must_be_internal_adapter"):
                    adapter_request({"action":"mailbox_create","resource_id":"00000000-0000-0000-0000-000000000001",
                        "payload":{},"idempotency_key":"mail-test"})

    def test_adapter_rejects_credentials_embedded_in_url(self):
        with patch.dict(os.environ, {"PICHO_MAIL_PROVISIONER_URL":"http://user:pass@mail-adapter:8443",
                                     "PICHO_MAIL_PROVISIONER_TOKEN":"unit-test-secret-at-least-32-bytes"}):
            with self.assertRaisesRegex(RuntimeError,"mail_provisioner_url_must_be_internal_adapter"):
                adapter_request({"action":"mailbox_create","resource_id":"00000000-0000-0000-0000-000000000001",
                    "payload":{},"idempotency_key":"mail-test"})

if __name__=="__main__":
    unittest.main()
