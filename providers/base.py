"""Model data bersama, HTTP client dengan TLS impersonation, dan ABC BaseProvider."""

from __future__ import annotations

import sys
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class HttpResponse:
    url: str
    status_code: int
    text: str
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class MovieItem:
    title: str
    url: str
    year: str = ""
    quality: str = ""
    rating: str = ""
    poster: str = ""
    provider: str = ""
    playability: str = "unknown"  # "high" | "medium" | "low" | "unknown"
    playability_note: str = ""

    def display_label(self, show_provider: bool = False) -> str:
        parts: list[str] = []
        if show_provider and self.provider:
            parts.append(f"[{self.provider}]")
        parts.append(self.title)
        meta = []
        if self.year:
            meta.append(self.year)
        if self.quality:
            meta.append(self.quality)
        if self.rating:
            meta.append(f"★ {self.rating}")
        if meta:
            parts.append(f"[{' | '.join(meta)}]")
        return " ".join(parts)


@dataclass
class EpisodeItem:
    title: str
    url: str
    season: int | None = None
    episode: int | None = None

    def display_label(self) -> str:
        if self.season is not None and self.episode is not None:
            return f"S{self.season:02d}E{self.episode:02d} - {self.title}"
        return self.title


@dataclass
class EmbedServer:
    name: str
    url: str
    quality: str = ""
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class SubtitleTrack:
    url: str
    language: str = "id"
    label: str = "Indonesia"


@dataclass
class StreamSource:
    url: str
    quality: str = "auto"
    server_name: str = ""
    stream_type: str = "hls"  # "hls" (.m3u8) atau "mp4"
    referer: str = ""
    user_agent: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    subtitles: list[SubtitleTrack] = field(default_factory=list)

    def display_label(self) -> str:
        parts = [self.server_name or "Server"]
        if self.quality:
            parts.append(f"[{self.quality}]")
        parts.append(f"({self.stream_type.upper()})")
        if self.subtitles:
            langs = ", ".join(sorted({s.label or s.language for s in self.subtitles}))
            parts.append(f"[Sub: {langs}]")
        return " ".join(parts)


@dataclass
class MovieDetails:
    title: str
    url: str
    year: str = ""
    rating: str = ""
    synopsis: str = ""
    poster: str = ""
    genres: list[str] = field(default_factory=list)
    servers: list[EmbedServer] = field(default_factory=list)
    episodes: list[EpisodeItem] = field(default_factory=list)
    subtitles: list[SubtitleTrack] = field(default_factory=list)
    playability: str = "unknown"
    playability_note: str = ""


class DebugLogger:
    """Logger sederhana ke stderr untuk mode --debug."""

    def __init__(self, enabled: bool = False) -> None:
        self.enabled = enabled

    def log(self, tag: str, message: str) -> None:
        if self.enabled:
            print(f"[DEBUG][{tag}] {message}", file=sys.stderr)


class HttpClient:
    """Wrapper HTTP dengan curl_cffi (TLS browser fingerprint) + fallback urllib."""

    def __init__(
        self,
        user_agent: str,
        impersonate: str = "chrome",
        timeout: int = 20,
        debug: DebugLogger | None = None,
    ) -> None:
        self.user_agent = user_agent
        self.impersonate = impersonate
        self.timeout = timeout
        self.debug = debug or DebugLogger(False)
        self._session: Any = None
        self._backend = "urllib"

        try:
            from curl_cffi import requests as cffi_requests  # type: ignore

            self._session = cffi_requests.Session(impersonate=self.impersonate)
            self._backend = f"curl_cffi({self.impersonate})"
        except ImportError:
            self._session = None
            self._backend = "urllib"

    @property
    def backend(self) -> str:
        return self._backend

    def _default_headers(self, referer: str = "", extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8,en;q=0.7",
        }
        if referer:
            headers["Referer"] = referer
        if extra:
            headers.update(extra)
        return headers

    def get(
        self,
        url: str,
        *,
        referer: str = "",
        headers: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
        timeout: int | None = None,
    ) -> HttpResponse:
        req_headers = self._default_headers(referer=referer, extra=headers)
        req_timeout = timeout or self.timeout
        self.debug.log("HTTP", f"GET {url} (backend={self._backend})")
        if referer:
            self.debug.log("HTTP", f"  Referer: {referer}")

        if self._session is not None:
            resp = self._session.get(
                url,
                headers=req_headers,
                params=params,
                timeout=req_timeout,
                allow_redirects=True,
            )
            self.debug.log("HTTP", f"  Status: {resp.status_code} | Final URL: {resp.url}")
            return HttpResponse(
                url=str(resp.url),
                status_code=int(resp.status_code),
                text=resp.text,
                headers={k.lower(): v for k, v in resp.headers.items()},
            )

        # Fallback urllib standar jika curl_cffi belum terpasang
        full_url = url
        if params:
            from urllib.parse import urlencode

            sep = "&" if "?" in url else "?"
            full_url = f"{url}{sep}{urlencode(params)}"

        request = urllib.request.Request(full_url, headers=req_headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=req_timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                status = getattr(resp, "status", 200)
                final_url = resp.geturl()
                self.debug.log("HTTP", f"  Status: {status} | Final URL: {final_url}")
                return HttpResponse(
                    url=final_url,
                    status_code=int(status),
                    text=body,
                    headers={k.lower(): v for k, v in resp.headers.items()},
                )
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            self.debug.log("HTTP", f"  Status: {exc.code} (HTTPError) | URL: {full_url}")
            return HttpResponse(
                url=full_url,
                status_code=int(exc.code),
                text=body,
                headers={k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])},
            )

    def post(
        self,
        url: str,
        *,
        data: dict[str, Any] | None = None,
        referer: str = "",
        headers: dict[str, str] | None = None,
        timeout: int | None = None,
    ) -> HttpResponse:
        req_headers = self._default_headers(referer=referer, extra=headers)
        req_timeout = timeout or self.timeout
        self.debug.log("HTTP", f"POST {url} (backend={self._backend})")

        if self._session is not None:
            resp = self._session.post(
                url,
                data=data,
                headers=req_headers,
                timeout=req_timeout,
                allow_redirects=True,
            )
            self.debug.log("HTTP", f"  Status: {resp.status_code} | Final URL: {resp.url}")
            return HttpResponse(
                url=str(resp.url),
                status_code=int(resp.status_code),
                text=resp.text,
                headers={k.lower(): v for k, v in resp.headers.items()},
            )

        from urllib.parse import urlencode

        encoded = urlencode(data or {}).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        request = urllib.request.Request(
            url, data=encoded, headers=req_headers, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=req_timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                status = getattr(resp, "status", 200)
                final_url = resp.geturl()
                self.debug.log("HTTP", f"  Status: {status} | Final URL: {final_url}")
                return HttpResponse(
                    url=final_url,
                    status_code=int(status),
                    text=body,
                    headers={k.lower(): v for k, v in resp.headers.items()},
                )
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            self.debug.log("HTTP", f"  Status: {exc.code} (HTTPError) | URL: {url}")
            return HttpResponse(
                url=url,
                status_code=int(exc.code),
                text=body,
                headers={k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])},
            )

    def post_json(
        self,
        url: str,
        *,
        payload: Any,
        referer: str = "",
        headers: dict[str, str] | None = None,
        timeout: int | None = None,
    ) -> HttpResponse:
        import json as _json

        body_str = payload if isinstance(payload, str) else _json.dumps(payload)
        req_headers = self._default_headers(referer=referer, extra=headers)
        req_headers.setdefault("Content-Type", "application/json")
        req_timeout = timeout or self.timeout
        self.debug.log("HTTP", f"POST(JSON) {url} (backend={self._backend})")

        if self._session is not None:
            resp = self._session.post(
                url,
                data=body_str,
                headers=req_headers,
                timeout=req_timeout,
                allow_redirects=True,
            )
            self.debug.log("HTTP", f"  Status: {resp.status_code} | Final URL: {resp.url}")
            return HttpResponse(
                url=str(resp.url),
                status_code=int(resp.status_code),
                text=resp.text,
                headers={k.lower(): v for k, v in resp.headers.items()},
            )

        request = urllib.request.Request(
            url, data=body_str.encode("utf-8"), headers=req_headers, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=req_timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                status = getattr(resp, "status", 200)
                final_url = resp.geturl()
                self.debug.log("HTTP", f"  Status: {status} | Final URL: {final_url}")
                return HttpResponse(
                    url=final_url,
                    status_code=int(status),
                    text=body,
                    headers={k.lower(): v for k, v in resp.headers.items()},
                )
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            self.debug.log("HTTP", f"  Status: {exc.code} (HTTPError) | URL: {url}")
            return HttpResponse(
                url=url,
                status_code=int(exc.code),
                text=body,
                headers={k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])},
            )


class BaseProvider(ABC):
    """Abstract base class untuk seluruh provider scraper film."""

    name: str = "base"

    def __init__(self, http: HttpClient, debug: DebugLogger | None = None) -> None:
        self.http = http
        self.debug = debug or http.debug

    @abstractmethod
    def search(self, query: str) -> list[MovieItem]:
        """Mencari daftar film berdasarkan kata kunci."""

    @abstractmethod
    def get_details(self, url: str) -> MovieDetails:
        """Mengambil detail film, daftar server embed/iframe, dan subtitle."""

    @abstractmethod
    def get_streams(self, url: str) -> list[StreamSource]:
        """Mengekstrak URL stream langsung (.m3u8/.mp4) beserta subtitle dari URL film/embed."""

    def get_catalog(self, category: str = "trending", page: int = 1) -> list[MovieItem]:
        """Mengambil daftar katalog film berdasarkan kategori (opsional di tiap provider)."""
        return []

    def get_by_genre(
        self, genre: str, *, country: str = "All", page: int = 1
    ) -> list[MovieItem]:
        """Mengambil daftar film berdasarkan genre (opsional di tiap provider)."""
        return []

    def clear_cache(self) -> None:
        """Menghapus cache internal provider (opsional di tiap provider)."""
        return None
