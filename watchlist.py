"""Penyimpanan lokal Watchlist / Bookmark film dalam format JSON."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from providers.base import MovieItem


@dataclass
class WatchlistEntry:
    title: str
    url: str
    provider: str = ""
    year: str = ""
    quality: str = ""
    rating: str = ""
    poster: str = ""
    added_at: str = ""

    def to_movie_item(self) -> MovieItem:
        return MovieItem(
            title=self.title,
            url=self.url,
            year=self.year,
            quality=self.quality,
            rating=self.rating,
            poster=self.poster,
            provider=self.provider,
        )

    @classmethod
    def from_movie_item(cls, item: MovieItem) -> WatchlistEntry:
        return cls(
            title=item.title,
            url=item.url,
            provider=item.provider,
            year=item.year,
            quality=item.quality,
            rating=item.rating,
            poster=item.poster,
            added_at=datetime.now(timezone.utc).isoformat(),
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WatchlistEntry:
        return cls(
            title=str(data.get("title", "")),
            url=str(data.get("url", "")),
            provider=str(data.get("provider", "")),
            year=str(data.get("year", "")),
            quality=str(data.get("quality", "")),
            rating=str(data.get("rating", "")),
            poster=str(data.get("poster", "")),
            added_at=str(data.get("added_at", "")),
        )


class WatchlistStore:
    """Menyimpan daftar bookmark/watchlist film secara lokal."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser()

    def _load_raw(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def _save_raw(self, items: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def list_entries(self) -> list[WatchlistEntry]:
        entries = [WatchlistEntry.from_dict(x) for x in self._load_raw()]
        entries.sort(key=lambda e: e.added_at, reverse=True)
        return entries

    def contains(self, url: str) -> bool:
        return any(e.url == url for e in self.list_entries())

    def add(self, item: MovieItem) -> WatchlistEntry:
        entry = WatchlistEntry.from_movie_item(item)
        entries = [e for e in self.list_entries() if e.url != item.url]
        entries.insert(0, entry)
        self._save_raw([asdict(e) for e in entries])
        return entry

    def remove(self, url: str) -> bool:
        entries = self.list_entries()
        filtered = [e for e in entries if e.url != url]
        if len(filtered) == len(entries):
            return False
        self._save_raw([asdict(e) for e in filtered])
        return True

    def toggle(self, item: MovieItem) -> bool:
        """Menambah jika belum ada, menghapus jika sudah ada. Return True jika sekarang tersimpan."""
        if self.contains(item.url):
            self.remove(item.url)
            return False
        self.add(item)
        return True
