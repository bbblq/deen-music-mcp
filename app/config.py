import os
import json
import secrets
import logging
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, Field

logger = logging.getLogger("deen-mcp.config")

PlatformType = Literal["netease", "kugou", "qq"]

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
CONFIG_PATH = DATA_DIR / "config.json"


class AppConfig(BaseModel):
    # Deen backend connection
    deen_base_url: str = Field(
        default_factory=lambda: os.environ.get(
            "DEEN_BASE_URL", "http://host.docker.internal:45600/app/deen-music-downloader"
        ).rstrip("/")
    )
    deen_username: str = Field(default_factory=lambda: os.environ.get("DEEN_USERNAME", ""))
    deen_password: str = Field(default_factory=lambda: os.environ.get("DEEN_PASSWORD", ""))

    # Music platform & fallback policy
    default_platform: PlatformType = Field(
        default_factory=lambda: os.environ.get("DEFAULT_PLATFORM", "netease")  # type: ignore[return-value]
    )
    enable_smart_fallback: bool = True
    fallback_order: list[PlatformType] = Field(default_factory=lambda: ["netease", "kugou", "qq"])
    enabled_platforms: list[PlatformType] = Field(default_factory=lambda: ["netease", "kugou", "qq"])

    # Inherited / synced download directory
    download_dir: str = ""
    sync_download_dir_to_deen: bool = False

    # MCP authentication (optional)
    mcp_auth_enabled: bool = Field(
        default_factory=lambda: os.environ.get("MCP_AUTH_ENABLED", "false").lower() == "true"
    )
    mcp_auth_token: str = Field(
        default_factory=lambda: os.environ.get("MCP_AUTH_TOKEN", "") or secrets.token_urlsafe(24)
    )

    # Public MCP URL & AI Prompt generator settings
    public_mcp_base_url: str = Field(
        default_factory=lambda: os.environ.get("PUBLIC_MCP_BASE_URL", "").rstrip("/")
    )
    server_name: str = Field(default_factory=lambda: os.environ.get("MCP_SERVER_NAME", "feiniu-music"))
    trigger_phrase: str = "帮我下载xxx歌 到飞牛音乐里"


class ConfigStore:
    """Thread/async-safe JSON-backed configuration store with hot-reload."""

    def __init__(self, path: Path = CONFIG_PATH) -> None:
        self.path = path
        self._config = self._load()

    def _load(self) -> AppConfig:
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                cfg = AppConfig.model_validate(raw)
                logger.info("Loaded config from %s", self.path)
                return cfg
            except Exception as exc:
                logger.warning("Failed to load %s (%s), falling back to defaults.", self.path, exc)
        cfg = AppConfig()
        try:
            self.save(cfg)
        except Exception as exc:
            logger.warning("Could not persist initial config to %s: %s", self.path, exc)
        return cfg

    @property
    def current(self) -> AppConfig:
        return self._config

    def save(self, cfg: AppConfig) -> AppConfig:
        cfg.deen_base_url = cfg.deen_base_url.strip().rstrip("/")
        cfg.public_mcp_base_url = cfg.public_mcp_base_url.strip().rstrip("/")
        cfg.server_name = (cfg.server_name or "feiniu-music").strip()
        if not cfg.mcp_auth_token:
            cfg.mcp_auth_token = secrets.token_urlsafe(24)
        if not cfg.enabled_platforms:
            cfg.enabled_platforms = [cfg.default_platform]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(cfg.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(self.path)
        self._config = cfg
        logger.info("Saved updated config to %s", self.path)
        return cfg

    def update(self, patch: dict) -> AppConfig:
        merged = self._config.model_dump()
        merged.update(patch)
        return self.save(AppConfig.model_validate(merged))


config_store = ConfigStore()
