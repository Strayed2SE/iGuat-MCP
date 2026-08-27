FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MCP_HOST=0.0.0.0 \
    MCP_PORT=8000

WORKDIR /app

COPY pyproject.toml ./
COPY iguat_mcp ./iguat_mcp
COPY server.py ./server.py

RUN pip install --no-cache-dir --upgrade "mcp==1.9.4" && pip install --no-cache-dir . && python -c "from mcp.server.fastmcp import FastMCP; import server; print(FastMCP.__name__)"

RUN useradd --create-home --uid 10001 appuser
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz')"

CMD ["python", "server.py"]
