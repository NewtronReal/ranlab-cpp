"""A minimal ranlab-api client on the standard library (urllib), for the CLI."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any


class ApiProblem(Exception):
    def __init__(self, status: int, body: dict[str, Any]) -> None:
        self.status = status
        self.body = body
        detail = body.get("detail") or body.get("title") or f"HTTP {status}"
        lines = [f"{detail} (HTTP {status})"]
        lines += [
            f"  {p.get('path', '')}: {p.get('message', '')}" for p in body.get("problems") or []
        ]
        super().__init__("\n".join(lines))


class ApiClient:
    def __init__(self, base_url: str | None = None, timeout: float = 600.0) -> None:
        url = base_url or os.environ.get("RANLAB_API", "http://127.0.0.1:8080")
        self.base_url = url.rstrip("/")
        self.timeout = timeout  # deploys pull images, which can take minutes

    def request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        content_type: str = "application/json",
    ) -> Any:
        headers = {"Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = content_type
        req = urllib.request.Request(
            self.base_url + path, data=body, method=method, headers=headers
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                problem = json.loads(raw)
            except ValueError:
                problem = {"detail": raw.decode(errors="replace")[:500]}
            raise ApiProblem(e.code, problem) from None
        except urllib.error.URLError as e:
            raise ConnectionError(f"cannot reach ranlab-api at {self.base_url}: {e.reason}") from e
