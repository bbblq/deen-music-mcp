import secrets
import logging
from pathlib import Path

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route

from app import __version__
from app.config import AppConfig, ConfigStore
from app.deen_client import DeenClient

logger = logging.getLogger("deen-mcp.webui")
STATIC_DIR = Path(__file__).parent / "static"


def create_webui_asgi_app(store: ConfigStore, deen: DeenClient) -> Starlette:
    async def index(_request: Request):
        return FileResponse(STATIC_DIR / "index.html")

    async def get_config(_request: Request):
        return JSONResponse(
            {
                "ok": True,
                "version": __version__,
                "config": store.current.model_dump(),
            }
        )

    async def save_config(request: Request):
        try:
            body = await request.json()
            old = store.current
            new_cfg = AppConfig.model_validate({**old.model_dump(), **body})
            store.save(new_cfg)

            if (
                new_cfg.deen_base_url != old.deen_base_url
                or new_cfg.deen_username != old.deen_username
                or new_cfg.deen_password != old.deen_password
            ):
                deen.invalidate_session()

            sync_msg = ""
            if new_cfg.sync_download_dir_to_deen and new_cfg.download_dir.strip():
                try:
                    res = await deen.update_output_dir(new_cfg.download_dir.strip())
                    if res.get("code") == 0:
                        sync_msg = "已同步更新 Deen 全局下载目录"
                    else:
                        sync_msg = f"配置已保存，但同步 Deen 目录返回：{res.get('msg', res)}"
                except Exception as exc:
                    sync_msg = f"配置已保存，但同步 Deen 目录失败：{exc}"

            return JSONResponse(
                {
                    "ok": True,
                    "config": store.current.model_dump(),
                    "message": sync_msg or "配置已保存并即时生效（无需重启容器）",
                }
            )
        except Exception as exc:
            logger.exception("Failed to save config")
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    async def sync_deen_info(request: Request):
        """Test Deen connection and pull live accounts + download directory."""
        try:
            body = {}
            try:
                body = await request.json()
            except Exception:
                pass

            # Temporarily apply provided connection fields if user hasn't clicked Save yet
            if any(k in body for k in ("deen_base_url", "deen_username", "deen_password")):
                patch = {
                    k: body[k]
                    for k in ("deen_base_url", "deen_username", "deen_password")
                    if k in body and body[k] is not None
                }
                if patch:
                    store.update(patch)
                    deen.invalidate_session()

            settings = await deen.get_settings()
            accounts = await deen.get_accounts()
            output_dir = settings.get("output_dir", "")

            if output_dir and not store.current.download_dir:
                store.update({"download_dir": output_dir})

            return JSONResponse(
                {
                    "ok": True,
                    "output_dir": output_dir,
                    "accounts": accounts,
                    "settings_summary": {
                        "output_dir": output_dir,
                        "level_netease": settings.get("level_netease"),
                        "level_kugou": settings.get("level_kugou"),
                        "level_qq": settings.get("level_qq"),
                        "download_mode": settings.get("download_mode"),
                    },
                }
            )
        except Exception as exc:
            logger.warning("Deen sync failed: %s", exc)
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)

    async def generate_token(_request: Request):
        return JSONResponse({"ok": True, "token": secrets.token_urlsafe(24)})

    return Starlette(
        routes=[
            Route("/", index),
            Route("/admin/api/config", get_config, methods=["GET"]),
            Route("/admin/api/config", save_config, methods=["POST"]),
            Route("/admin/api/deen-sync", sync_deen_info, methods=["POST"]),
            Route("/admin/api/generate-token", generate_token, methods=["POST"]),
        ]
    )
