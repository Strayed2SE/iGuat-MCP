from types import SimpleNamespace

import iguat_mcp.api as api_module
from iguat_mcp.api import ApiClient, TokenManager
from iguat_mcp.config import Settings, ZoneConfig


class FakeResponse:
    status_code = 200

    def json(self):
        return {"status": 200, "data": {"ok": True}}


class FakeAsyncClient:
    last = None
    calls = 0

    def __init__(self, **kwargs):
        FakeAsyncClient.last = self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def request(self, method, url, **kwargs):
        FakeAsyncClient.calls += 1
        self.method = method
        self.url = url
        self.kwargs = kwargs
        return FakeResponse()


async def test_zone_request_uses_zone_specific_base_and_key(monkeypatch):
    monkeypatch.setattr(api_module.httpx, "AsyncClient", FakeAsyncClient)
    settings = Settings(
        user_token="token",
        public_api_key="public",
        admin_api_key="admin",
        host="127.0.0.1",
        port=8000,
        cache_ttl=600,
        max_concurrency=2,
        max_major_classes=20,
        zones={"csm": ZoneConfig("csm", "https://csm.example", "csm-key")},
    )
    client = ApiClient(settings, TokenManager("token"))
    await client.request("csm", "GET", "/readonly")
    assert FakeAsyncClient.last.url == "https://csm.example/readonly"
    assert FakeAsyncClient.last.kwargs["headers"]["usertoken"] == "token"
    assert FakeAsyncClient.last.kwargs["headers"]["sign"]


async def test_get_requests_are_cached_for_timetable_reloads(monkeypatch):
    monkeypatch.setattr(api_module.httpx, "AsyncClient", FakeAsyncClient)
    FakeAsyncClient.calls = 0
    settings = Settings(
        user_token="token",
        public_api_key="public",
        admin_api_key="admin",
        host="127.0.0.1",
        port=8000,
        cache_ttl=600,
        max_concurrency=2,
        max_major_classes=20,
        zones={"main": ZoneConfig("main", "https://main.example", "main-key")},
    )
    client = ApiClient(settings, TokenManager("token"))
    params = {"xn": "2025", "xq": "1", "zc": 5, "bjdm": "20250700301"}
    await client.request("main", "GET", "/service/ClassKcap/v2/Kcap", params=params)
    await client.request("main", "GET", "/service/ClassKcap/v2/Kcap", params=params)
    assert FakeAsyncClient.calls == 1
