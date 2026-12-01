import re
import asyncio
import logging
from typing import Any

import httpx

from app.config import ConfigStore, PlatformType

logger = logging.getLogger("deen-mcp.client")

COVER_KEYWORDS = (
    "原唱", "翻唱", "cover", "伴奏", "铃声", "女声版", "女生版", "男声版", "男生版",
    "弦乐版", "钢琴版", "纯音乐", "dj版", "dj", "片段", "串烧", "再次寻找",
)


class DeenClient:
    """Async client for Deen Music Downloader with auto-login & live config hot-reload."""

    def __init__(self, store: ConfigStore) -> None:
        self.store = store
        self._cookie: str | None = None
        self._cookie_key: tuple[str, str, str] | None = None
        self._login_lock = asyncio.Lock()

    def invalidate_session(self) -> None:
        self._cookie = None
        self._cookie_key = None

    def _current_key(self) -> tuple[str, str, str]:
        cfg = self.store.current
        return (cfg.deen_base_url, cfg.deen_username, cfg.deen_password)

    async def _login(
        self,
        base_url: str | None = None,
        username: str | None = None,
        password: str | None = None,
    ) -> str:
        async with self._login_lock:
            cfg = self.store.current
            url = (base_url or cfg.deen_base_url).rstrip("/")
            user = username if username is not None else cfg.deen_username
            pwd = password if password is not None else cfg.deen_password

            async with httpx.AsyncClient(
                timeout=15.0,
                follow_redirects=False,
                headers={"Connection": "close"},
            ) as client:
                resp = await client.post(
                    f"{url}/login",
                    data={"username": user, "password": pwd},
                )
                session_cookie = resp.cookies.get("md_session")
                if not session_cookie:
                    for header_val in resp.headers.get_list("set-cookie"):
                        if "md_session=" in header_val:
                            session_cookie = header_val.split("md_session=", 1)[1].split(";", 1)[0]
                            break
                if not session_cookie:
                    raise RuntimeError(
                        f"Deen 登录失败 (HTTP {resp.status_code})，请检查 Deen 地址和用户名/密码。"
                    )
                if base_url is None:
                    self._cookie = session_cookie
                    self._cookie_key = (url, user, pwd)
                logger.info("Logged into Deen (%s) and refreshed md_session cookie.", url)
                return session_cookie

    async def request_json(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        cfg = self.store.current
        key = self._current_key()
        if not self._cookie or self._cookie_key != key:
            await self._login()

        for attempt in range(2):
            headers = {
                "Connection": "close",
                "Cookie": f"md_session={self._cookie}",
            }
            if json_body is not None:
                headers["Content-Type"] = "application/json"

            async with httpx.AsyncClient(
                timeout=timeout,
                follow_redirects=False,
                headers=headers,
            ) as client:
                resp = await client.request(
                    method,
                    f"{cfg.deen_base_url}{path}",
                    json=json_body,
                    params=params,
                )

            is_auth_expired = (
                resp.status_code in (301, 302, 303, 401, 403)
                or "text/html" in resp.headers.get("content-type", "")
            )
            if is_auth_expired and attempt == 0:
                logger.info("Deen session expired, re-authenticating...")
                await self._login()
                continue

            resp.raise_for_status()
            return resp.json()

        raise RuntimeError("Deen API request failed after re-authentication.")

    async def get_accounts(self) -> list[dict[str, Any]]:
        res = await self.request_json("GET", "/api/accounts")
        if res.get("code") == 0 and isinstance(res.get("data"), list):
            return res["data"]
        return []

    async def get_settings(self) -> dict[str, Any]:
        res = await self.request_json("GET", "/api/settings")
        if res.get("code") == 0 and isinstance(res.get("data"), dict):
            return res["data"]
        return {}

    async def update_output_dir(self, output_dir: str) -> dict[str, Any]:
        return await self.request_json(
            "PUT",
            "/api/settings",
            json_body={"output_dir": output_dir.strip()},
        )

    async def search_songs(self, query: str, platform: str, limit: int = 10, offset: int = 0) -> list[dict[str, Any]]:
        try:
            res = await self.request_json(
                "POST",
                "/api/discover/search",
                json_body={
                    "keyword": query,
                    "type": "song",
                    "limit": limit,
                    "offset": offset,
                    "platform": platform,
                },
            )
            if res.get("code") == 0:
                return (res.get("data") or {}).get("items") or []
        except Exception as exc:
            logger.warning("Search on %s failed: %s", platform, exc)
        return []

    async def wait_for_song_record(self, song_id: str, max_wait: float = 8.0) -> dict[str, Any] | None:
        deadline = asyncio.get_event_loop().time() + max_wait
        sid = str(song_id)
        last_match = None
        while asyncio.get_event_loop().time() < deadline:
            try:
                songs_res = await self.request_json("GET", "/api/songs", params={"per_page": 10, "page": 1})
                data = songs_res.get("data")
                items = (data or {}).get("items") if isinstance(data, dict) else (data if isinstance(data, list) else [])
                for item in items or []:
                    if str(item.get("id")) == sid:
                        last_match = item
                        if item.get("status") in ("success", "failed"):
                            return item
                        break
            except Exception:
                pass
            await asyncio.sleep(1.2)
        return last_match

    async def try_download_candidate(
        self,
        candidate: dict[str, Any],
        platform: str,
    ) -> tuple[bool, str, dict[str, Any] | None]:
        if candidate.get("downloaded"):
            return True, "already_downloaded", None

        dl_res = await self.request_json(
            "POST",
            "/api/discover/download-song",
            json_body={
                "song_id": str(candidate.get("id")),
                "name": candidate.get("name", ""),
                "artists": candidate.get("artists", ""),
                "fee": int(candidate.get("fee") or 0),
                "platform": platform,
            },
        )
        if dl_res.get("code") != 0:
            return False, dl_res.get("msg", "入队失败"), None

        record = await self.wait_for_song_record(str(candidate.get("id")))
        if record and record.get("status") == "failed":
            return False, record.get("error_msg") or "下载失败", record

        return True, dl_res.get("msg", "已加入下载队列"), record


def parse_keyword_and_artist(keyword: str, artist: str = "") -> tuple[str, str]:
    kw = keyword.strip()
    art = artist.strip()
    if not art and " " in kw:
        parts = kw.split(None, 1)
        return parts[1].strip(), parts[0].strip()
    return kw, art


def extract_hint_artist(items: list[dict[str, Any]]) -> str:
    for item in items[:5]:
        name = str(item.get("name", ""))
        m = re.search(r"原唱[：:\s]*([^\)\）\]】\s]+)", name)
        if m:
            return m.group(1).strip()
    return ""


def is_cover_song(item: dict[str, Any], target_song: str) -> bool:
    name = str(item.get("name", "")).lower()
    album = str(item.get("album", "")).lower()
    target = target_song.lower()
    for tag in COVER_KEYWORDS:
        if tag not in target and (tag in name or tag in album):
            return True
    return False


def score_song(
    item: dict[str, Any],
    target_song: str,
    target_artist: str = "",
) -> tuple[int, int, int, int]:
    name = str(item.get("name", "")).strip().lower()
    artists = str(item.get("artists", "")).strip().lower()
    song_low = target_song.strip().lower()
    art_low = target_artist.strip().lower()

    artist_match = 0
    if art_low:
        if art_low in artists:
            artist_match = 3
        elif art_low in name:
            artist_match = 0
        else:
            artist_match = -2

    cover_score = -2 if is_cover_song(item, song_low) else 2

    if name == song_low:
        name_score = 3
    elif name.startswith(song_low):
        name_score = 2
    elif song_low in name:
        name_score = 1
    else:
        name_score = 0

    not_live = 0 if "live" in name or "演唱会" in str(item.get("album", "")).lower() else 1
    return (artist_match, cover_score, name_score, not_live)


def pick_best_song(
    items: list[dict[str, Any]],
    keyword: str,
    artist: str = "",
) -> tuple[dict[str, Any], tuple[int, int, int, int]]:
    target_song, target_artist = parse_keyword_and_artist(keyword, artist)
    if not target_artist:
        target_artist = extract_hint_artist(items)
    best = max(items, key=lambda x: score_song(x, target_song, target_artist))
    return best, score_song(best, target_song, target_artist)


def needs_original_fallback(
    score: tuple[int, int, int, int],
    keyword: str,
    artist: str = "",
    all_items: list[dict[str, Any]] | None = None,
) -> bool:
    _, target_artist = parse_keyword_and_artist(keyword, artist)
    if not target_artist and all_items:
        target_artist = extract_hint_artist(all_items)

    artist_match, cover_score, name_score, _ = score
    if target_artist and artist_match < 3:
        return True
    if cover_score < 0:
        return True
    if name_score == 0:
        return True
    return False
