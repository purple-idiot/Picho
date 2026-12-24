"""Small synchronous Python SDK for the Picho Hosting control plane."""
from __future__ import annotations

import json
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class PichoError(RuntimeError):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


class PichoClient:
    def __init__(self, base_url: str, access_token: str, timeout: float = 15.0):
        self.base_url = base_url.rstrip("/")
        self.access_token = access_token
        self.timeout = timeout

    def _request(
        self, method: str, path: str, payload: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> Any:
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/json",
        }
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode("utf-8")
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        request = Request(self.base_url + path, data=body, headers=headers, method=method)
        try:
            with urlopen(request, timeout=self.timeout) as response:
                raw = response.read()
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise PichoError(exc.code, detail) from exc
        except (URLError, TimeoutError) as exc:
            raise PichoError(0, str(exc)) from exc
        return json.loads(raw.decode("utf-8")) if raw else None

    def create_deployment(
        self, *, name: str, repository_url: str, runtime: str,
        branch: str = "main", plan: str = "shared",
        commit_sha: str | None = None, idempotency_key: str,
    ) -> dict[str, Any]:
        payload = {
            "name": name,
            "repository_url": repository_url,
            "branch": branch,
            "runtime": runtime,
            "plan": plan,
        }
        if commit_sha is not None:
            payload["commit_sha"] = commit_sha
        return self._request(
            "POST", "/api/v1/deployments", payload, idempotency_key=idempotency_key
        )

    def get_deployment(self, deployment_id: str) -> dict[str, Any]:
        return self._request("GET", f"/api/v1/deployments/{deployment_id}")

    def list_deployments(self, limit: int = 50) -> list[dict[str, Any]]:
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        return self._request("GET", f"/api/v1/deployments?limit={limit}")
