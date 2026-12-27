"""Registry & factory semua provider scraper film (termasuk mode auto multi-provider)."""

from __future__ import annotations

from config_loader import AppConfig
from mirror_registry import fetch_remote_mirrors
from providers.auto import AutoProvider
from providers.base import BaseProvider, DebugLogger, HttpClient
from providers.indo_scraper import IndoScraper
from providers.moviebox import MovieBoxProvider
from providers.muvipro import MuviproProvider

AVAILABLE_PROVIDERS: tuple[str, ...] = (
    "auto",
    "moviebox",
    "dutafilm",
    "ngefilm",
    "indomax",
    "savefilm",
    "blurayufr",
    "indo_scraper",
)

_MUVIPRO_SEARCH_PATHS: dict[str, str] = {
    "dutafilm": "/?s={query}",
    "ngefilm": "/?s={query}&post_type[]=post&post_type[]=tv",
    "indomax": "/?s={query}&post_type[]=post&post_type[]=tv",
    "savefilm": "/?s={query}",
    "blurayufr": "/?s={query}",
}


def _make_http(config: AppConfig, logger: DebugLogger) -> HttpClient:
    return HttpClient(
        user_agent=config.user_agent,
        impersonate=config.impersonate,
        timeout=config.timeout,
        debug=logger,
    )


def _build_single_provider(
    name: str,
    config: AppConfig,
    mirrors_map: dict[str, list[str]],
    *,
    mirror_override: str | None = None,
    use_playwright: bool = False,
    logger: DebugLogger,
) -> BaseProvider:
    http = _make_http(config, logger)
    key = name.lower()

    if key == "moviebox":
        return MovieBoxProvider(
            http=http,
            preferred_sub_langs=config.subtitle_lang,
            debug=logger,
        )

    if key in _MUVIPRO_SEARCH_PATHS:
        mirrors = (
            [mirror_override.rstrip("/")]
            if mirror_override
            else list(mirrors_map.get(key) or config.provider_mirrors.get(key) or [])
        )
        return MuviproProvider(
            name=key,
            http=http,
            mirrors=mirrors,
            search_path=_MUVIPRO_SEARCH_PATHS[key],
            preferred_sub_langs=config.subtitle_lang,
            use_playwright=use_playwright,
            playwright_timeout_ms=config.playwright_timeout_ms,
            debug=logger,
        )

    if key == "indo_scraper":
        mirrors = (
            [mirror_override.rstrip("/")]
            if mirror_override
            else list(config.mirrors)
        )
        return IndoScraper(
            http=http,
            mirrors=mirrors,
            preferred_sub_langs=config.subtitle_lang,
            use_playwright=use_playwright,
            playwright_timeout_ms=config.playwright_timeout_ms,
            debug=logger,
        )

    available = ", ".join(AVAILABLE_PROVIDERS)
    raise ValueError(f"Provider '{name}' tidak dikenal. Tersedia: {available}")


def create_provider(
    config: AppConfig,
    *,
    provider_name: str | None = None,
    mirror_override: str | None = None,
    use_playwright: bool | None = None,
    sync_mirrors: bool = False,
    verify_streams: bool | None = None,
    debug: bool = False,
) -> BaseProvider:
    """Membuat instance provider aktif (atau AutoProvider multi-sumber)."""
    logger = DebugLogger(enabled=debug)
    base_http = _make_http(config, logger)

    name = (provider_name or config.active_provider or "auto").lower()
    playwright_enabled = (
        config.use_playwright_fallback if use_playwright is None else use_playwright
    )
    do_verify = config.verify_streams if verify_streams is None else verify_streams

    # Sinkronisasi mirror remote jika mode auto atau provider Muvipro
    mirrors_map: dict[str, list[str]] = {
        k.lower(): list(v) for k, v in config.provider_mirrors.items()
    }
    if not mirror_override and (name == "auto" or name in _MUVIPRO_SEARCH_PATHS or sync_mirrors):
        mirrors_map = fetch_remote_mirrors(
            base_http, config, force=sync_mirrors, debug=logger
        )

    if name == "auto":
        order = config.provider_order or ["moviebox", "ngefilm", "indomax", "savefilm", "blurayufr"]
        sub_providers: list[BaseProvider] = []
        for pname in order:
            if pname == "auto":
                continue
            try:
                sub_providers.append(
                    _build_single_provider(
                        pname,
                        config,
                        mirrors_map,
                        mirror_override=None,
                        use_playwright=playwright_enabled,
                        logger=logger,
                    )
                )
            except ValueError:
                logger.log("INIT", f"Provider '{pname}' di provider_order tidak dikenal, dilewati.")

        return AutoProvider(
            http=base_http,
            providers=sub_providers,
            verify_streams=do_verify,
            debug=logger,
        )

    return _build_single_provider(
        name,
        config,
        mirrors_map,
        mirror_override=mirror_override,
        use_playwright=playwright_enabled,
        logger=logger,
    )
