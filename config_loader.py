"""Loader konfigurasi lintas platform untuk film-cli."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from platform_utils import default_data_dir, default_download_dir


def _resolve_default_config_path() -> Path:
    local_cfg = Path(__file__).resolve().parent / "config.json"
    if local_cfg.exists():
        return local_cfg
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bundled = Path(meipass) / "config.json"
        if bundled.exists():
            return bundled
    return local_cfg


DEFAULT_CONFIG_PATH = _resolve_default_config_path()

DEFAULT_PROVIDER_MIRRORS: dict[str, list[str]] = {
    "moviebox": ["https://themoviebox.org"],
    "dutafilm": ["http://178.62.39.119"],
    "ngefilm": ["https://new39.ngefilm.site"],
    "indomax": ["https://idmxl.ink", "https://akses19.indomax21.xyz"],
    "savefilm": ["https://new13.savefilm21info.com"],
    "blurayufr": ["https://blurayufr.site"],
}


@dataclass
class AppConfig:
    active_provider: str = "auto"
    provider_order: list[str] = field(
        default_factory=lambda: [
            "moviebox",
            "dutafilm",
            "ngefilm",
            "indomax",
            "savefilm",
            "blurayufr",
        ]
    )
    auto_sync_mirrors: bool = True
    mirror_registry_url: str = (
        "https://raw.githubusercontent.com/Asm0d3usX/CloudX/builds/Website.json"
    )
    mirror_cache_ttl_hours: float = 6.0
    provider_mirrors: dict[str, list[str]] = field(
        default_factory=lambda: {k: list(v) for k, v in DEFAULT_PROVIDER_MIRRORS.items()}
    )
    mirrors: list[str] = field(
        default_factory=lambda: [
            "https://new39.ngefilm.site",
            "https://idmxl.ink",
            "https://new13.savefilm21info.com",
            "https://blurayufr.site",
        ]
    )
    verify_streams: bool = True
    quality: str = "720p"
    subtitle_lang: list[str] = field(
        default_factory=lambda: ["id", "ind", "indonesia", "indonesian"]
    )
    player_backend: str = "auto"  # auto | mpv | vlc | termux_mpv | termux_vlc
    mpv_path: str = "mpv"
    mpv_extra_args: list[str] = field(
        default_factory=lambda: ["--hwdec=auto-safe", "--save-position-on-quit=no"]
    )
    fzf_path: str = "fzf"
    yt_dlp_path: str = "yt-dlp"
    ffmpeg_path: str = "ffmpeg"
    download_dir: str = "auto"
    history_file: str = "auto"
    watchlist_file: str = "auto"
    mirrors_cache_file: str = "auto"
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36"
    )
    impersonate: str = "chrome"
    timeout: int = 15
    use_playwright_fallback: bool = False
    playwright_timeout_ms: int = 20000

    @property
    def resolved_history_path(self) -> Path:
        if not self.history_file or self.history_file == "auto":
            return default_data_dir() / "history.json"
        return Path(self.history_file).expanduser()

    @property
    def resolved_watchlist_path(self) -> Path:
        if not self.watchlist_file or self.watchlist_file == "auto":
            return default_data_dir() / "watchlist.json"
        return Path(self.watchlist_file).expanduser()

    @property
    def resolved_download_dir(self) -> Path:
        if not self.download_dir or self.download_dir == "auto":
            return default_download_dir()
        return Path(self.download_dir).expanduser()

    @property
    def resolved_mirrors_cache_path(self) -> Path:
        if not self.mirrors_cache_file or self.mirrors_cache_file == "auto":
            return default_data_dir() / "mirrors_cache.json"
        return Path(self.mirrors_cache_file).expanduser()


def load_config(path: str | Path | None = None) -> AppConfig:
    """Membaca config.json dan menggabungkannya dengan nilai default."""
    cfg_path = Path(path).expanduser() if path else DEFAULT_CONFIG_PATH
    raw: dict[str, Any] = {}
    if cfg_path.exists():
        with cfg_path.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)

    defaults = AppConfig()
    merged_pm: dict[str, list[str]] = {
        k: list(v) for k, v in defaults.provider_mirrors.items()
    }
    raw_pm = raw.get("provider_mirrors")
    if isinstance(raw_pm, dict):
        for k, v in raw_pm.items():
            if isinstance(v, list):
                cleaned = [str(u).rstrip("/") for u in v if u]
                if cleaned:
                    merged_pm[str(k).lower()] = cleaned

    return AppConfig(
        active_provider=str(raw.get("active_provider", defaults.active_provider)),
        provider_order=[
            str(p).lower()
            for p in raw.get("provider_order", defaults.provider_order)
            if p
        ],
        auto_sync_mirrors=bool(
            raw.get("auto_sync_mirrors", defaults.auto_sync_mirrors)
        ),
        mirror_registry_url=str(
            raw.get("mirror_registry_url", defaults.mirror_registry_url)
        ),
        mirror_cache_ttl_hours=float(
            raw.get("mirror_cache_ttl_hours", defaults.mirror_cache_ttl_hours)
        ),
        provider_mirrors=merged_pm,
        mirrors=[str(m).rstrip("/") for m in raw.get("mirrors", defaults.mirrors) if m],
        verify_streams=bool(raw.get("verify_streams", defaults.verify_streams)),
        quality=str(raw.get("quality", defaults.quality)),
        subtitle_lang=[
            str(s).lower() for s in raw.get("subtitle_lang", defaults.subtitle_lang)
        ],
        player_backend=str(raw.get("player_backend", defaults.player_backend)).lower(),
        mpv_path=str(raw.get("mpv_path", defaults.mpv_path)),
        mpv_extra_args=[
            str(a) for a in raw.get("mpv_extra_args", defaults.mpv_extra_args)
        ],
        fzf_path=str(raw.get("fzf_path", defaults.fzf_path)),
        yt_dlp_path=str(raw.get("yt_dlp_path", defaults.yt_dlp_path)),
        ffmpeg_path=str(raw.get("ffmpeg_path", defaults.ffmpeg_path)),
        download_dir=str(raw.get("download_dir", defaults.download_dir)),
        history_file=str(raw.get("history_file", defaults.history_file)),
        watchlist_file=str(raw.get("watchlist_file", defaults.watchlist_file)),
        mirrors_cache_file=str(
            raw.get("mirrors_cache_file", defaults.mirrors_cache_file)
        ),
        user_agent=str(raw.get("user_agent", defaults.user_agent)),
        impersonate=str(raw.get("impersonate", defaults.impersonate)),
        timeout=int(raw.get("timeout", defaults.timeout)),
        use_playwright_fallback=bool(
            raw.get("use_playwright_fallback", defaults.use_playwright_fallback)
        ),
        playwright_timeout_ms=int(
            raw.get("playwright_timeout_ms", defaults.playwright_timeout_ms)
        ),
    )
