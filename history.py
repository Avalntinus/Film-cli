"""Manajemen riwayat tontonan & posisi terakhir (resume) dalam file JSON lokal."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def format_timestamp(seconds: float) -> str:
    """Mengubah detik menjadi format HH:MM:SS atau MM:SS."""
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


@dataclass
class HistoryEntry:
    title: str
    url: str
    provider: str = "indo_scraper"
    year: str = ""
    quality: str = ""
    server_name: str = ""
    stream_url: str = ""
    referer: str = ""
    user_agent: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    subtitle_url: str = ""
    position_seconds: float = 0.0
    duration_seconds: float = 0.0
    updated_at: str = ""

    def resume_seconds(self) -> float:
        """Mengembalikan posisi resume yang aman (0 jika video sudah hampir/selesai ditonton)."""
        if self.position_seconds < 10:
            return 0.0
        if self.duration_seconds > 0:
            if (
                self.position_seconds >= self.duration_seconds - 15
                or (self.position_seconds / self.duration_seconds) >= 0.95
            ):
                return 0.0
        return self.position_seconds

    def progress_label(self) -> str:
        pos = format_timestamp(self.position_seconds)
        if self.duration_seconds > 0:
            dur = format_timestamp(self.duration_seconds)
            pct = min(100, int((self.position_seconds / self.duration_seconds) * 100))
            return f"{pos}/{dur} ({pct}%)"
        if self.position_seconds > 0:
            return f"di {pos}"
        return "baru mulai"

    def display_label(self) -> str:
        meta = [self.progress_label()]
        if self.year:
            meta.insert(0, self.year)
        if self.quality:
            meta.append(self.quality)
        if self.server_name:
            meta.append(self.server_name)
        return f"{self.title} [{' | '.join(meta)}]"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> HistoryEntry:
        return cls(
            title=str(data.get("title", "")),
            url=str(data.get("url", "")),
            provider=str(data.get("provider", "indo_scraper")),
            year=str(data.get("year", "")),
            quality=str(data.get("quality", "")),
            server_name=str(data.get("server_name", "")),
            stream_url=str(data.get("stream_url", "")),
            referer=str(data.get("referer", "")),
            user_agent=str(data.get("user_agent", "")),
            headers=dict(data.get("headers") or {}),
            subtitle_url=str(data.get("subtitle_url", "")),
            position_seconds=float(data.get("position_seconds", 0.0) or 0.0),
            duration_seconds=float(data.get("duration_seconds", 0.0) or 0.0),
            updated_at=str(data.get("updated_at", "")),
        )


class HistoryStore:
    """Penyimpanan riwayat tontonan lokal berbasis JSON."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser()

    def _load_raw(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        try:
            with self.path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def _save_raw(self, items: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(".tmp")
        with tmp_path.open("w", encoding="utf-8") as fh:
            json.dump(items, fh, ensure_ascii=False, indent=2)
        tmp_path.replace(self.path)

    def list_entries(self) -> list[HistoryEntry]:
        entries = [HistoryEntry.from_dict(item) for item in self._load_raw()]
        entries.sort(key=lambda e: e.updated_at, reverse=True)
        return entries

    def get(self, url: str) -> HistoryEntry | None:
        for entry in self.list_entries():
            if entry.url == url:
                return entry
        return None

    def record(self, entry: HistoryEntry, *, max_entries: int = 100) -> HistoryEntry:
        """Menyimpan atau memperbarui riwayat berdasarkan URL film."""
        entry.updated_at = datetime.now(timezone.utc).isoformat()
        entries = [e for e in self.list_entries() if e.url != entry.url]
        entries.insert(0, entry)
        entries = entries[:max_entries]
        self._save_raw([asdict(e) for e in entries])
        return entry

    def remove(self, url: str) -> bool:
        entries = self.list_entries()
        filtered = [e for e in entries if e.url != url]
        if len(filtered) == len(entries):
            return False
        self._save_raw([asdict(e) for e in filtered])
        return True

    def clear(self) -> None:
        if self.path.exists():
            self.path.unlink()
