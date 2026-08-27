from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def read_secret(name: str, default: str | None = None) -> str | None:
    """Read an environment value or a Docker-style *_FILE secret."""
    file_name = os.getenv(f"{name}_FILE")
    if file_name:
        value = Path(file_name).read_text(encoding="utf-8").strip()
        return value or default
    value = os.getenv(name)
    return value.strip() if value else default


@dataclass(frozen=True)
class ZoneConfig:
    name: str
    base_url: str
    sign_key: str | None
    timeout: float = 10.0


@dataclass(frozen=True)
class Settings:
    user_token: str | None
    public_api_key: str | None
    admin_api_key: str | None
    host: str
    port: int
    cache_ttl: int
    max_concurrency: int
    max_major_classes: int
    zones: dict[str, ZoneConfig]

    @classmethod
    def from_env(cls) -> "Settings":
        def integer(name: str, default: int) -> int:
            try:
                return int(os.getenv(name, str(default)))
            except ValueError as exc:
                raise ValueError(f"{name} must be an integer") from exc

        def number(name: str, default: float) -> float:
            try:
                return float(os.getenv(name, str(default)))
            except ValueError as exc:
                raise ValueError(f"{name} must be a number") from exc

        zones = {
            "main": ZoneConfig(
                "main",
                os.getenv("IGUAT_MAIN_API_BASE", "https://app.guat.edu.cn/mp_weixin_api"),
                read_secret("IGUAT_MAIN_SIGN_KEY"),
                timeout=number("IGUAT_API_TIMEOUT", 30.0),
            ),
            "class_sign": ZoneConfig(
                "class_sign",
                os.getenv("IGUAT_CLASS_SIGN_API_BASE", "https://app.guat.edu.cn/class_sign_api"),
                read_secret("IGUAT_CLASS_SIGN_KEY"),
                timeout=number("IGUAT_API_TIMEOUT", 30.0),
            ),
            "csm": ZoneConfig(
                "csm",
                os.getenv("IGUAT_CSM_API_BASE", "https://app.guat.edu.cn/csm_api"),
                read_secret("IGUAT_CSM_SIGN_KEY"),
                timeout=number("IGUAT_API_TIMEOUT", 30.0),
            ),
            "alumni": ZoneConfig(
                "alumni",
                os.getenv("IGUAT_ALUMNI_API_BASE", "https://app.guat.edu.cn/alumni_api"),
                read_secret("IGUAT_ALUMNI_SIGN_KEY"),
                timeout=number("IGUAT_API_TIMEOUT", 30.0),
            ),
            "site": ZoneConfig(
                "site",
                os.getenv("IGUAT_SITE_API_BASE", "https://app.guat.edu.cn/siteApi/iGuat"),
                read_secret("IGUAT_SITE_SIGN_KEY"),
                timeout=number("IGUAT_API_TIMEOUT", 30.0),
            ),
        }
        return cls(
            user_token=read_secret("IGUAT_USER_TOKEN"),
            public_api_key=read_secret("MCP_PUBLIC_API_KEY"),
            admin_api_key=read_secret("MCP_ADMIN_API_KEY"),
            host=os.getenv("MCP_HOST", "0.0.0.0"),
            port=integer("MCP_PORT", 8000),
            cache_ttl=integer("MCP_CACHE_TTL", 600),
            max_concurrency=integer("MCP_MAX_CONCURRENCY", 8),
            max_major_classes=integer("MCP_MAX_MAJOR_CLASSES", 20),
            zones=zones,
        )
