import io
import unittest
import zipfile
from uuid import uuid4
from unittest.mock import patch

from fastapi.testclient import TestClient
from app.auth import issue_access_token
from app.main import app
from app.releases import validate_archive


def zip_bytes(name="index.html", body=b"<h1>Hello</h1>"):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, body)
    return stream.getvalue()

def zip_entries(entries):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, body in entries:
            archive.writestr(name, body)
    return stream.getvalue()


class ReleaseArchiveTests(unittest.TestCase):
    def test_valid_zip_archive_is_accepted(self):
        validate_archive(zip_bytes())

    def test_invalid_zip_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "invalid_zip_archive"):
            validate_archive(b"not a zip file")

    def test_zip_slip_path_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "unsafe_archive_path"):
            validate_archive(zip_bytes("../outside.txt"))

    def test_empty_archive_is_rejected(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w"):
            pass
        with self.assertRaisesRegex(ValueError, "archive_file_count_out_of_range"):
            validate_archive(stream.getvalue())

    def test_parent_component_at_end_of_path_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "unsafe_archive_path"):
            validate_archive(zip_bytes("folder/.."))

    def test_file_directory_collision_is_rejected_before_upload(self):
        data = zip_entries([("assets", b"file"), ("assets/app.js", b"child")])
        with self.assertRaisesRegex(ValueError, "archive_path_type_collision"):
            validate_archive(data)

    def test_reserved_environment_files_are_rejected_before_upload(self):
        with self.assertRaisesRegex(ValueError, "reserved_archive_path"):
            validate_archive(zip_bytes(".env.production", b"SECRET=value"))


class CustomerReleaseApiTests(unittest.TestCase):
    def setUp(self):
        self.session_validation = patch("app.auth.validate_session")
        self.session_validation.start()
        self.client = TestClient(app)
        self.tenant_id = str(uuid4())
        token = issue_access_token("customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=self.tenant_id)
        self.headers = {"Authorization":"Bearer "+token}

    def tearDown(self):
        self.client.close()
        self.session_validation.stop()

    @patch("app.main.store_release")
    def test_upload_is_scoped_to_customer_tenant(self, store):
        site_id = uuid4()
        store.return_value = {"id":str(uuid4()),"site_id":str(site_id),"status":"uploaded"}
        response = self.client.post(f"/api/v1/customer/sites/{site_id}/releases",
            headers=self.headers, files={"file":("site.zip",zip_bytes(),"application/zip")})
        self.assertEqual(response.status_code,201)
        store.assert_called_once()
        self.assertEqual(store.call_args.args[0],self.tenant_id)
        self.assertEqual(store.call_args.args[1],site_id)

    def test_upload_requires_zip_filename(self):
        response = self.client.post(f"/api/v1/customer/sites/{uuid4()}/releases",
            headers=self.headers, files={"file":("site.tar",b"not a zip","application/octet-stream")})
        self.assertEqual(response.status_code,422)

    def test_upload_requires_customer_authentication(self):
        response = self.client.post(f"/api/v1/customer/sites/{uuid4()}/releases",
            files={"file":("site.zip",zip_bytes(),"application/zip")})
        self.assertEqual(response.status_code,401)


if __name__ == "__main__":
    unittest.main()
