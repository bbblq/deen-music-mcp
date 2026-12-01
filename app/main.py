import os
import sys
import asyncio
import logging

import uvicorn

from app import __version__
from app.config import config_store
from app.deen_client import DeenClient
from app.mcp_server import build_mcp_server, create_mcp_asgi_app
from app.webui_server import create_webui_asgi_app

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("deen-mcp")

MCP_HOST = os.environ.get("MCP_HOST", "0.0.0.0")
MCP_PORT = int(os.environ.get("MCP_PORT", "45610"))
WEBUI_HOST = os.environ.get("WEBUI_HOST", "0.0.0.0")
WEBUI_PORT = int(os.environ.get("WEBUI_PORT", "45611"))


async def serve_dual() -> None:
    deen = DeenClient(config_store)
    mcp = build_mcp_server(config_store, deen)

    mcp_app = create_mcp_asgi_app(mcp, config_store, host=MCP_HOST)
    webui_app = create_webui_asgi_app(config_store, deen)

    mcp_server = uvicorn.Server(
        uvicorn.Config(mcp_app, host=MCP_HOST, port=MCP_PORT, log_level="info")
    )
    webui_server = uvicorn.Server(
        uvicorn.Config(webui_app, host=WEBUI_HOST, port=WEBUI_PORT, log_level="info")
    )

    logger.info("Deen Music MCP v%s starting...", __version__)
    logger.info("  [PUBLIC-SAFE] MCP Server   : http://%s:%s (/mcp, /sse, /health)", MCP_HOST, MCP_PORT)
    logger.info("  [LAN-ONLY]    Admin WebUI  : http://%s:%s (/)", WEBUI_HOST, WEBUI_PORT)

    await asyncio.gather(mcp_server.serve(), webui_server.serve())


def main() -> None:
    if "--stdio" in sys.argv:
        deen = DeenClient(config_store)
        mcp = build_mcp_server(config_store, deen)
        mcp.run(transport="stdio")
    else:
        asyncio.run(serve_dual())


if __name__ == "__main__":
    main()
