import re

from iguat_mcp.api import ApiClient, TokenManager


def test_sign_headers_use_timestamp_salt_and_token():
    headers = ApiClient.make_headers("key", "token")
    assert headers["usertoken"] == "token"
    assert re.fullmatch(r"\d+-[0-9a-f]{32}", headers["sign"])
    assert re.fullmatch(r"[0-9a-f]{12}", headers["salt"])


async def test_token_manager_replace_and_invalidate():
    manager = TokenManager("old")
    assert manager.available
    await manager.invalidate()
    assert not manager.available
    await manager.replace("new")
    assert manager.available
    assert await manager.require() == "new"
