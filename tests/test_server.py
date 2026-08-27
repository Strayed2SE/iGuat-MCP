from dataclasses import replace

from starlette.testclient import TestClient

import server


def test_healthz_requires_an_active_token(monkeypatch):
    monkeypatch.setattr(server.token_manager, "_token", "token")
    monkeypatch.setattr(server.token_manager, "_invalid", False)
    response = TestClient(server.app).get("/healthz")
    assert response.status_code == 200
    assert response.json()["token_available"] is True


def test_mcp_requires_public_api_key(monkeypatch):
    monkeypatch.setattr(server, "settings", replace(server.settings, public_api_key="public"))
    monkeypatch.setattr(server.token_manager, "_token", "token")
    monkeypatch.setattr(server.token_manager, "_invalid", False)
    response = TestClient(server.app).get("/mcp")
    assert response.status_code == 401


def test_admin_token_replacement(monkeypatch):
    monkeypatch.setattr(server, "settings", replace(server.settings, admin_api_key="admin"))
    response = TestClient(server.app).put(
        "/admin/token",
        headers={"Authorization": "Bearer admin"},
        json={"token": "replacement"},
    )
    assert response.status_code == 200
    assert server.token_manager.available
