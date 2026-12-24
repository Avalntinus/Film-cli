"""Sinkronisasi otomatis domain mirror aktif dari registry JSON komunitas (dengan cache lokal)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from config_loader import AppConfig
from providers.base import DebugLogger, HttpClient


def _load_cache(cache_path: Path, ttl_seconds: float) -> dict[str, list[str]] | None:
    if not cache_path.exists():
        return None
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        fetched_at = float(data.get("fetched_at", 0))
        if time.time() - fetched_at > ttl_seconds:
            return None
        mirrors = data.get("mirrors")
        if isinstance(mirrors, dict):
            return {
                str(k).lower(): [str(u).rstrip("/") for u in v if u]
                for k, v in mirrors.items()
                if isinstance(v, list)
            }
    except Exception:
        return None
    return None


def _save_cache(cache_path: Path, mirrors: dict[str, list[str]]) -> None:
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"fetched_at": time.time(), "mirrors": mirrors}
        tmp = cache_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(cache_path)
    except OSError:
        pass


def fetch_remote_mirrors(
    http: HttpClient,
    config: AppConfig,
    *,
    force: bool = False,
    debug: DebugLogger | None = None,
) -> dict[str, list[str]]:
    """Mengambil daftar domain mirror terbaru dan menggabungkannya dengan config.json."""
    logger = debug or http.debug
    merged: dict[str, list[str]] = {
        k.lower(): list(v) for k, v in config.provider_mirrors.items()
    }

    if not config.auto_sync_mirrors and not force:
        return merged
    if not config.mirror_registry_url:
        return merged

    cache_path = config.resolved_mirrors_cache_path
    ttl_seconds = max(60.0, config.mirror_cache_ttl_hours * 3600.0)

    remote_data: dict[str, list[str]] | None = None
    if not force:
        remote_data = _load_cache(cache_path, ttl_seconds)
        if remote_data:
            logger.log("MIRROR-SYNC", f"Memakai cache mirror lokal ({cache_path})")

    if remote_data is None:
        logger.log("MIRROR-SYNC", f"Mengunduh daftar mirror dari {config.mirror_registry_url}")
        try:
            resp = http.get(config.mirror_registry_url, timeout=8)
            if resp.status_code == 200 and resp.text.strip():
                raw: Any = json.loads(resp.text)
                if isinstance(raw, dict):
                    remote_data = {}
                    for k, v in raw.items():
                        if isinstance(v, list):
                            urls = [str(u).rstrip("/") for u in v if isinstance(u, str) and u.startswith("http")]
                            if urls:
                                remote_data[str(k).lower()] = urls
                        elif isinstance(v, str) and v.startswith("http"):
                            remote_data[str(k).lower()] = [v.rstrip("/")]
                    _save_cache(cache_path, remote_data)
                    logger.log("MIRROR-SYNC", f"Berhasil sinkronisasi {len(remote_data)} provider dari remote registry")
        except Exception as exc:
            logger.log("MIRROR-SYNC", f"Gagal sinkronisasi remote mirror (pakai config lokal): {exc}")

    if remote_data:
        for provider_key, urls in remote_data.items():
            existing = merged.get(provider_key, [])
            # Prioritaskan domain terbaru dari remote registry, simpan lokal sebagai cadangan
            combined: list[str] = []
            for u in urls + existing:
                if u not in combined:
                    combined.append(u)
            merged[provider_key] = combined

    return merged
