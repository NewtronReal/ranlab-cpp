"""The container image serves the built UI from the API's own origin."""

from __future__ import annotations

from fakes import FakeNetd, FakeRuntime
from fastapi.testclient import TestClient
from ranlab_controller.api import LabService, create_app
from ranlab_controller.api.main import mount_ui
from ranlab_controller.api.service import MemoryStore


def test_ui_is_served_at_root_and_api_routes_still_win(tmp_path):
    (tmp_path / "index.html").write_text("<div id=root></div>")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "index-abc.js").write_text("console.log(1)")
    rt, nd = FakeRuntime(), FakeNetd()
    app = create_app(LabService(MemoryStore(), lambda: rt, nd.session))
    mount_ui(app, tmp_path)
    client = TestClient(app)

    r = client.get("/")
    assert r.status_code == 200 and "<div id=root>" in r.text
    assert r.headers["content-type"].startswith("text/html")
    assert client.get("/assets/index-abc.js").text == "console.log(1)"
    # The API is untouched: JSON, and its own 404s (problem+json), not the UI's.
    assert client.get("/api/v1/labs").json() == []
    missing = client.get("/api/v1/labs/nope")
    assert missing.status_code == 404
    assert missing.headers["content-type"] == "application/problem+json"
    with client.websocket_connect("/api/v1/ws") as ws:  # the WebSocket route still matches
        assert ws.receive_json()["type"] in ("live", "gap", "event")
    assert client.get("/../etc/passwd").status_code == 404
