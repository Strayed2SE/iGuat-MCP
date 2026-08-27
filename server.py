from __future__ import annotations

import logging
import os
from typing import Any, get_type_hints

import uvicorn
from mcp.server.fastmcp import FastMCP
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from iguat_mcp.api import ApiClient, TokenManager
from iguat_mcp.config import Settings
from iguat_mcp.service import IguatService

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger(__name__)

settings = Settings.from_env()
token_manager = TokenManager(settings.user_token)
api_client = ApiClient(settings, token_manager)
service = IguatService(api_client, settings.max_major_classes)

def _register_tool(function):
    # MCP 1.9.x expects concrete classes in __annotations__.
    # Resolve postponed annotations before FastMCP inspects the function.
    function.__annotations__ = get_type_hints(function, globalns=globals(), localns=globals())
    return mcp.tool()(function)

mcp = FastMCP(
    "iguat-readonly",
    instructions="只提供 i桂航课表和校区的只读查询，不执行任何账户或业务写操作。",
    host=settings.host,
    port=settings.port,
    streamable_http_path="/mcp",
    stateless_http=True,
)


@_register_tool
async def search_classes(major: str, grade: str | None = None, college: str | None = None) -> dict[str, Any]:
    """搜索指定专业、年级和学院的班级。"""
    return await service.search_classes(major, grade=grade, college=college)


@_register_tool
async def get_current_term() -> dict[str, Any]:
    """获取教务系统当前学期信息。"""
    return await service.current_term()


@_register_tool
async def get_xnxq(term: str | None = None, grade: str | None = None) -> dict[str, Any]:
    """获取可用 Xnxq 学期列表，可选择当前或下一个等任意已发布学期。"""
    return await service.get_xnxq(term=term, grade=grade)


@_register_tool
async def get_class_schedule(class_code: str, term: str | None = None, week: int = 1, grade: str | None = None) -> dict[str, Any]:
    """查询班级某学期某周课表。"""
    return await service.class_schedule(class_code, term=term, week=week, grade=grade)


@_register_tool
async def get_ta_schedule(query: str, term: str | None = None, week: int = 1) -> dict[str, Any]:
    """按姓名或学号查询 Ta 的脱敏课表。"""
    return await service.ta_schedule(query, term=term, week=week)


@_register_tool
async def infer_major_campus(
    major: str,
    grade: str | None = None,
    term: str | None = None,
    week: int = 1,
) -> dict[str, Any]:
    """根据班级课表中的教学楼出现次数判断专业所在校区。"""
    return await service.infer_major_campus(major, grade=grade, term=term, week=week)


class AccessMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        path = request.url.path
        if path == "/mcp" or path.startswith("/mcp/"):
            if not _authorized(request, settings.public_api_key):
                return JSONResponse({"error": "缺少或错误的公共 API Key"}, status_code=401)
            if not token_manager.available:
                return JSONResponse({"error": "服务 token 不可用，请联系管理员"}, status_code=503)
        return await call_next(request)


def _bearer(request: Request) -> str | None:
    value = request.headers.get("authorization", "")
    scheme, _, token = value.partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


def _authorized(request: Request, expected: str | None) -> bool:
    return bool(expected) and _bearer(request) == expected


async def healthz(request: Request) -> Response:
    active = token_manager.available
    return JSONResponse(
        {"status": "ok" if active else "degraded", "token_available": active},
        status_code=200 if active else 503,
    )


async def replace_token(request: Request) -> Response:
    if not _authorized(request, settings.admin_api_key):
        return JSONResponse({"error": "管理员鉴权失败"}, status_code=401)
    try:
        body = await request.json()
        token = body.get("token") if isinstance(body, dict) else None
        if not isinstance(token, str) or not token.strip():
            return JSONResponse({"error": "token 不能为空"}, status_code=400)
        await token_manager.replace(token)
        return JSONResponse({"status": "ok"})
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception:
        logger.exception("token replacement failed")
        return JSONResponse({"error": "token 更新失败"}, status_code=500)


app = mcp.streamable_http_app()
app.add_middleware(AccessMiddleware)
app.add_route("/healthz", healthz, methods=["GET"])
app.add_route("/admin/token", replace_token, methods=["PUT"])


if __name__ == "__main__":
    uvicorn.run(app, host=settings.host, port=settings.port, log_level=os.getenv("LOG_LEVEL", "info").lower())
