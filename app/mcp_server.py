import json
import hmac
import logging
from typing import Any, Literal

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from app import __version__
from app.config import ConfigStore, PlatformType
from app.deen_client import (
    DeenClient,
    extract_hint_artist,
    needs_original_fallback,
    parse_keyword_and_artist,
    pick_best_song,
)

logger = logging.getLogger("deen-mcp.mcp")


class MCPTokenAuthMiddleware(BaseHTTPMiddleware):
    """Optional Bearer / Query Token auth for MCP endpoints (/mcp, /sse, /messages)."""

    def __init__(self, app, store: ConfigStore) -> None:
        super().__init__(app)
        self.store = store

    async def dispatch(self, request: Request, call_next):
        cfg = self.store.current
        if not cfg.mcp_auth_enabled or request.url.path == "/health":
            return await call_next(request)

        expected = cfg.mcp_auth_token or ""
        provided = ""

        auth_header = request.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            provided = auth_header[7:].strip()
        if not provided:
            provided = request.query_params.get("token", "").strip()

        if not expected or not provided or not hmac.compare_digest(provided, expected):
            return JSONResponse(
                {
                    "error": "unauthorized",
                    "message": "Invalid or missing MCP access token. Provide Authorization: Bearer <token> or ?token=<token>.",
                },
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )

        return await call_next(request)


def build_mcp_server(store: ConfigStore, deen: DeenClient) -> MCPServer:
    mcp = MCPServer(
        name="deen-music-downloader",
        title="飞牛音乐下载器 (Deen Music MCP)",
        version=__version__,
        instructions=(
            "通过 NAS 上的 Deen 音乐下载器搜索并下载音乐到默认目录。"
            "当用户要求下载歌曲时，优先调用 quick_download_song（支持智能识别原唱并自动切换备用平台）；"
            "当用户想先查看列表挑选版本时，调用 search_music 再调用 download_song。"
        ),
    )

    @mcp.tool()
    async def quick_download_song(
        keyword: str,
        artist: str = "",
        platform: PlatformType | None = None,
    ) -> str:
        """一键搜索歌曲并将最匹配的原唱直接下载到默认音乐目录（未指定平台时使用 WebUI 配置的默认平台，若无原唱或下载失败可自动切换备用平台）。

        Args:
            keyword: 歌曲名，或 "歌手 歌名"（例如 "晴天" 或 "周杰伦 晴天"）
            artist: 可选，指定歌手名以更精准匹配（例如 "周杰伦"）
            platform: 可选，指定音乐平台："netease"（网易云）、"kugou"（酷狗音乐）、"qq"（QQ音乐）；留空则使用默认配置
        """
        cfg = store.current
        primary_platform: PlatformType = platform or cfg.default_platform
        allowed = set(cfg.enabled_platforms or ["netease", "kugou", "qq"])

        query = (
            f"{artist} {keyword}".strip()
            if artist and artist.lower() not in keyword.lower()
            else keyword.strip()
        )

        # Build platform priority chain respecting WebUI config
        fallback_order: list[str] = [primary_platform]
        if cfg.enable_smart_fallback:
            for fb in cfg.fallback_order:
                if fb in allowed and fb not in fallback_order:
                    fallback_order.append(fb)

        primary_items = await deen.search_songs(query, primary_platform, limit=10)
        hint_artist = artist.strip()
        if not hint_artist:
            _, hint_artist = parse_keyword_and_artist(keyword, artist)
        if not hint_artist and primary_items:
            hint_artist = extract_hint_artist(primary_items)

        candidates_by_platform: list[tuple[str, dict[str, Any], tuple[int, int, int, int], list[dict[str, Any]]]] = []
        if primary_items:
            best_primary, score_primary = pick_best_song(primary_items, keyword, hint_artist)
            candidates_by_platform.append((primary_platform, best_primary, score_primary, primary_items))
            need_fallback = cfg.enable_smart_fallback and needs_original_fallback(
                score_primary, keyword, hint_artist, primary_items
            )
        else:
            need_fallback = cfg.enable_smart_fallback

        if need_fallback:
            fb_query = (
                f"{hint_artist} {keyword}".strip()
                if hint_artist and hint_artist.lower() not in query.lower()
                else query
            )
            for fb_plat in fallback_order[1:]:
                fb_items = await deen.search_songs(fb_query, fb_plat, limit=10)
                if fb_items:
                    best_fb, score_fb = pick_best_song(fb_items, keyword, hint_artist)
                    candidates_by_platform.append((fb_plat, best_fb, score_fb, fb_items))
                    if not needs_original_fallback(score_fb, keyword, hint_artist, fb_items):
                        break

        if not candidates_by_platform:
            return json.dumps(
                {"ok": False, "error": f"在 {primary_platform} 及备用平台均未找到与「{query}」相关的歌曲"},
                ensure_ascii=False,
            )

        candidates_by_platform.sort(
            key=lambda item: (item[2], -fallback_order.index(item[0])),
            reverse=True,
        )

        errors: list[str] = []
        for chosen_plat, best_song, _score, plat_items in candidates_by_platform:
            ok, msg, record = await deen.try_download_candidate(best_song, chosen_plat)
            if ok:
                alternatives = [
                    {
                        "song_id": str(s.get("id")),
                        "name": s.get("name"),
                        "artists": s.get("artists"),
                        "album": s.get("album"),
                        "downloaded": bool(s.get("downloaded")),
                        "platform": chosen_plat,
                    }
                    for s in plat_items[:5]
                    if s.get("id") != best_song.get("id")
                ][:3]
                status_str = (
                    "already_downloaded"
                    if msg == "already_downloaded"
                    else (record.get("status") if record else "queued")
                )
                return json.dumps(
                    {
                        "ok": True,
                        "status": status_str,
                        "platform_used": chosen_plat,
                        "fallback_triggered": chosen_plat != primary_platform,
                        "message": (
                            f"《{best_song.get('name')}》- {best_song.get('artists')} 已经在默认目录中下载过了。"
                            if status_str == "already_downloaded"
                            else msg
                        ),
                        "song": {
                            "song_id": str(best_song.get("id")),
                            "name": best_song.get("name"),
                            "artists": best_song.get("artists"),
                            "album": best_song.get("album"),
                            "fee": best_song.get("fee", 0),
                            "platform": chosen_plat,
                        },
                        "download_record": record,
                        "alternatives": alternatives,
                    },
                    ensure_ascii=False,
                )
            errors.append(f"{chosen_plat}: {msg}")

        tried = {c[0] for c in candidates_by_platform}
        fb_query = (
            f"{hint_artist} {keyword}".strip()
            if hint_artist and hint_artist.lower() not in query.lower()
            else query
        )
        for fb_plat in fallback_order:
            if fb_plat in tried:
                continue
            fb_items = await deen.search_songs(fb_query, fb_plat, limit=10)
            if not fb_items:
                continue
            best_fb, _ = pick_best_song(fb_items, keyword, hint_artist)
            ok, msg, record = await deen.try_download_candidate(best_fb, fb_plat)
            if ok:
                status_str = (
                    "already_downloaded"
                    if msg == "already_downloaded"
                    else (record.get("status") if record else "queued")
                )
                return json.dumps(
                    {
                        "ok": True,
                        "status": status_str,
                        "platform_used": fb_plat,
                        "fallback_triggered": fb_plat != primary_platform,
                        "message": msg,
                        "song": {
                            "song_id": str(best_fb.get("id")),
                            "name": best_fb.get("name"),
                            "artists": best_fb.get("artists"),
                            "album": best_fb.get("album"),
                            "fee": best_fb.get("fee", 0),
                            "platform": fb_plat,
                        },
                        "download_record": record,
                        "previous_errors": errors,
                    },
                    ensure_ascii=False,
                )
            errors.append(f"{fb_plat}: {msg}")

        return json.dumps({"ok": False, "status": "failed", "errors": errors}, ensure_ascii=False)

    @mcp.tool()
    async def search_music(
        keyword: str,
        platform: PlatformType | None = None,
        search_type: Literal["song", "album"] = "song",
        limit: int = 10,
        page: int = 1,
    ) -> str:
        """在 Deen 音乐下载器中搜索歌曲或专辑，返回列表供选择。

        Args:
            keyword: 搜索关键词（歌曲名、歌手名或专辑名）
            platform: 平台："netease"、"kugou"、"qq"；留空则使用默认平台
            search_type: 搜索类型："song"（歌曲）或 "album"（专辑）
            limit: 每页返回条数（1~50，默认 10）
            page: 页码（从 1 开始）
        """
        chosen_platform = platform or store.current.default_platform
        limit = max(1, min(50, limit))
        page = max(1, page)
        offset = (page - 1) * limit
        res = await deen.request_json(
            "POST",
            "/api/discover/search",
            json_body={
                "keyword": keyword.strip(),
                "type": search_type,
                "limit": limit,
                "offset": offset,
                "platform": chosen_platform,
            },
        )
        if res.get("code") != 0:
            return json.dumps({"ok": False, "error": res.get("msg", "搜索失败")}, ensure_ascii=False)
        data = res.get("data") or {}
        items = data.get("items") or []
        return json.dumps(
            {
                "ok": True,
                "platform": chosen_platform,
                "type": search_type,
                "page": data.get("page", page),
                "total": data.get("total", len(items)),
                "items": items,
            },
            ensure_ascii=False,
        )

    @mcp.tool()
    async def download_song(
        song_id: str,
        name: str,
        artists: str,
        platform: PlatformType | None = None,
        fee: int = 0,
    ) -> str:
        """下载指定单曲到默认音乐目录（参数来自 search_music 的返回结果）。"""
        chosen_platform = platform or store.current.default_platform
        res = await deen.request_json(
            "POST",
            "/api/discover/download-song",
            json_body={
                "song_id": str(song_id),
                "name": name,
                "artists": artists,
                "fee": int(fee),
                "platform": chosen_platform,
            },
        )
        record = await deen.wait_for_song_record(str(song_id)) if res.get("code") == 0 else None
        return json.dumps(
            {
                "ok": res.get("code") == 0,
                "status": (record.get("status") if record else "queued") if res.get("code") == 0 else "failed",
                "message": res.get("msg", ""),
                "song": {"song_id": str(song_id), "name": name, "artists": artists, "platform": chosen_platform},
                "download_record": record,
            },
            ensure_ascii=False,
        )

    @mcp.tool()
    async def download_album(
        album_id: str,
        album_name: str,
        platform: PlatformType | None = None,
    ) -> str:
        """下载整张专辑到默认音乐目录。"""
        chosen_platform = platform or store.current.default_platform
        res = await deen.request_json(
            "POST",
            "/api/discover/album-download",
            json_body={
                "album_id": str(album_id),
                "album_name": album_name,
                "platform": chosen_platform,
            },
        )
        return json.dumps(
            {
                "ok": res.get("code") == 0,
                "message": res.get("msg", ""),
                "album": {"album_id": str(album_id), "album_name": album_name, "platform": chosen_platform},
            },
            ensure_ascii=False,
        )

    @mcp.tool()
    async def get_download_status(limit: int = 10) -> str:
        """查看当前正在进行的下载任务和最近下载记录。"""
        limit = max(1, min(50, limit))
        tasks_res = await deen.request_json("GET", "/api/tasks")
        songs_res = await deen.request_json("GET", "/api/songs", params={"per_page": limit, "page": 1})
        return json.dumps(
            {
                "ok": True,
                "active_tasks": tasks_res.get("data", tasks_res),
                "recent_songs": songs_res.get("data", songs_res),
            },
            ensure_ascii=False,
        )

    return mcp


def create_mcp_asgi_app(mcp: MCPServer, store: ConfigStore, host: str = "0.0.0.0") -> Starlette:
    sec = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    streamable_app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        host=host,
        transport_security=sec,
    )
    sse_app = mcp.sse_app(
        sse_path="/sse",
        message_path="/messages/",
        host=host,
        transport_security=sec,
    )

    async def health(_request: Request):
        return JSONResponse(
            {
                "status": "ok",
                "service": "deen-music-mcp",
                "version": __version__,
                "auth_enabled": store.current.mcp_auth_enabled,
                "endpoints": {
                    "streamable_http": "/mcp",
                    "sse": "/sse",
                },
            }
        )

    return Starlette(
        routes=[
            Route("/health", health),
            *streamable_app.routes,
            *sse_app.routes,
        ],
        middleware=[Middleware(MCPTokenAuthMiddleware, store=store)],
        lifespan=streamable_app.router.lifespan_context,
    )
