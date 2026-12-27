"""Aggregator multi-provider dengan pencarian paralel & failover otomatis saat provider down."""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable
from urllib.parse import urlparse

from providers.base import (
    BaseProvider,
    DebugLogger,
    HttpClient,
    MovieDetails,
    MovieItem,
    StreamSource,
)
from providers.embed_extractor import is_stream_playable

_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]+")
_YEAR_PARENS_RE = re.compile(r"\((19\d{2}|20\d{2})\)|\[[^\]]+\]")


def _clean_match_title(title: str) -> str:
    stripped = _YEAR_PARENS_RE.sub(" ", title or "")
    normalized = _NON_ALNUM_RE.sub(" ", stripped.lower())
    return re.sub(r"\s+", " ", normalized).strip()


def _title_similarity_score(query: str, title: str) -> int:
    """Skor kecocokan judul terhadap query (semakin kecil semakin relevan)."""
    q_norm = _clean_match_title(query)
    t_norm = _clean_match_title(title)
    if not q_norm or not t_norm:
        return 50
    if q_norm == t_norm:
        return 0
    if t_norm.startswith(q_norm):
        return 1
    if q_norm in t_norm:
        return 2
    q_words = set(q_norm.split())
    t_words = set(t_norm.split())
    if q_words and q_words.issubset(t_words):
        return 3
    overlap = len(q_words & t_words)
    if overlap > 0:
        return 4 + (len(q_words) - overlap)
    return 30


class AutoProvider(BaseProvider):
    """Menggabungkan banyak provider sekaligus dengan failover otomatis."""

    name = "auto"

    def __init__(
        self,
        http: HttpClient,
        providers: list[BaseProvider],
        *,
        verify_streams: bool = True,
        debug: DebugLogger | None = None,
    ) -> None:
        super().__init__(http, debug=debug)
        self.providers = providers
        self.provider_map: dict[str, BaseProvider] = {p.name: p for p in providers}
        self.verify_streams = verify_streams
        self.last_search_errors: dict[str, str] = {}

    def get_subprovider(self, name: str | None = None, url: str = "") -> BaseProvider:
        if name and name in self.provider_map:
            return self.provider_map[name]
        if url:
            host = urlparse(url).netloc.lower()
            for p in self.providers:
                mirror = getattr(p, "active_mirror", "") or getattr(p, "main_url", "")
                if mirror and urlparse(mirror).netloc.lower() == host:
                    return p
                for m in getattr(p, "mirrors", []):
                    if urlparse(m).netloc.lower() == host:
                        return p
        return self.providers[0]

    def search(self, query: str, page: int = 1) -> list[MovieItem]:
        """Mencari film ke semua provider aktif secara paralel."""
        self.last_search_errors.clear()
        all_results: list[MovieItem] = []

        def run_one(provider: BaseProvider) -> tuple[str, list[MovieItem], str | None]:
            try:
                try:
                    items = provider.search(query, page=page)  # type: ignore[call-arg]
                except TypeError:
                    items = provider.search(query) if page <= 1 else []
                return provider.name, items, None
            except Exception as exc:
                return provider.name, [], f"{type(exc).__name__}: {exc}"

        with ThreadPoolExecutor(max_workers=max(1, len(self.providers))) as pool:
            futures = [pool.submit(run_one, p) for p in self.providers]
            for fut in as_completed(futures):
                pname, items, err = fut.result()
                if err:
                    self.last_search_errors[pname] = err
                    self.debug.log("AUTO", f"Provider '{pname}' dilewati (error): {err}")
                else:
                    self.debug.log("AUTO", f"Provider '{pname}' mengembalikan {len(items)} hasil")
                    all_results.extend(items)

        order_index = {p.name: idx for idx, p in enumerate(self.providers)}
        all_results.sort(
            key=lambda item: (
                _title_similarity_score(query, item.title),
                order_index.get(item.provider, 99),
                item.title.lower(),
            )
        )
        return all_results

    def get_catalog(self, category: str = "trending", page: int = 1) -> list[MovieItem]:
        """Mengambil katalog film (trending/indonesia/latest/series/horror_id/anime) dengan failover."""
        results: list[MovieItem] = []
        seen_urls: set[str] = set()

        # Ambil dari 2 provider teratas yang aktif secara paralel agar cepat & kaya pilihan
        candidates = self.providers[:2] if len(self.providers) >= 2 else list(self.providers)

        def run_cat(p: BaseProvider) -> tuple[str, list[MovieItem]]:
            try:
                return p.name, p.get_catalog(category, page=page)
            except Exception as exc:
                self.debug.log("AUTO", f"Katalog '{category}' di [{p.name}] gagal: {exc}")
                return p.name, []

        with ThreadPoolExecutor(max_workers=max(1, len(candidates))) as pool:
            futs = [pool.submit(run_cat, p) for p in candidates]
            by_provider: dict[str, list[MovieItem]] = {}
            for fut in as_completed(futs):
                pname, items = fut.result()
                by_provider[pname] = items

        for p in candidates:
            for it in by_provider.get(p.name, []):
                if it.url not in seen_urls:
                    seen_urls.add(it.url)
                    results.append(it)

        # Failover ke provider sisa jika 2 teratas gagal
        if not results:
            for p in self.providers[2:]:
                try:
                    items = p.get_catalog(category, page=page)
                    if items:
                        return items
                except Exception as exc:
                    self.debug.log("AUTO", f"Fallback katalog [{p.name}] gagal: {exc}")

        return results

    def get_by_genre(
        self, genre: str, *, country: str = "All", page: int = 1
    ) -> list[MovieItem]:
        """Mengambil daftar film berdasarkan genre secara paralel + failover otomatis."""
        results: list[MovieItem] = []
        seen_urls: set[str] = set()
        candidates = self.providers[:3] if len(self.providers) >= 3 else list(self.providers)

        def run_genre(p: BaseProvider) -> tuple[str, list[MovieItem]]:
            try:
                return p.name, p.get_by_genre(genre, country=country, page=page)
            except Exception as exc:
                self.debug.log("AUTO", f"Genre '{genre}' di [{p.name}] gagal: {exc}")
                return p.name, []

        with ThreadPoolExecutor(max_workers=max(1, len(candidates))) as pool:
            futs = [pool.submit(run_genre, p) for p in candidates]
            by_provider: dict[str, list[MovieItem]] = {}
            for fut in as_completed(futs):
                pname, items = fut.result()
                by_provider[pname] = items

        for p in candidates:
            for it in by_provider.get(p.name, []):
                if it.url not in seen_urls:
                    seen_urls.add(it.url)
                    results.append(it)

        if not results:
            for p in self.providers[3:]:
                try:
                    items = p.get_by_genre(genre, country=country, page=page)
                    if items:
                        return items
                except Exception as exc:
                    self.debug.log("AUTO", f"Fallback genre [{p.name}] gagal: {exc}")

        return results

    def get_details(self, url: str, *, provider_name: str | None = None) -> MovieDetails:
        sub = self.get_subprovider(provider_name, url)
        return sub.get_details(url)

    def _filter_playable(
        self, provider: BaseProvider, streams: list[StreamSource]
    ) -> list[StreamSource]:
        if not streams or not self.verify_streams:
            return streams

        playable: list[StreamSource] = []
        # Uji stream dengan domain/server unik terlebih dahulu agar cepat
        tested_hosts: dict[str, bool] = {}
        for st in streams:
            host = urlparse(st.url).netloc.lower()
            # Jika host + stream_type sudah pernah lolos probe di batch ini, langsung terima
            cache_key = f"{host}:{st.stream_type}:{st.server_name}"
            if cache_key in tested_hosts:
                if tested_hosts[cache_key]:
                    playable.append(st)
                continue
            ok = is_stream_playable(provider.http, st, timeout=8, debug=self.debug)
            tested_hosts[cache_key] = ok
            if ok:
                playable.append(st)

        return playable

    def get_streams(self, url: str, *, provider_name: str | None = None) -> list[StreamSource]:
        sub = self.get_subprovider(provider_name, url)
        streams = sub.get_streams(url)
        return self._filter_playable(sub, streams)

    def get_streams_with_failover(
        self,
        movie: MovieItem,
        *,
        on_status: Callable[[str], None] | None = None,
    ) -> tuple[list[StreamSource], str, str]:
        """Ekstrak stream dari provider utama; jika gagal/mati, otomatis cari ke provider lain."""
        def notify(msg: str) -> None:
            if on_status:
                on_status(msg)
            self.debug.log("FAILOVER", msg)

        primary = self.get_subprovider(movie.provider, movie.url)
        notify(f"Mengekstrak stream dari [{primary.name}]...")
        try:
            primary_streams = self._filter_playable(primary, primary.get_streams(movie.url))
            if primary_streams:
                return primary_streams, primary.name, movie.url
        except Exception as exc:
            self.debug.log("FAILOVER", f"Error di provider utama '{primary.name}': {exc}")

        clean_query = _clean_match_title(movie.title)
        if not clean_query:
            return [], primary.name, movie.url

        notify(
            f"Provider [{primary.name}] tidak menghasilkan stream aktif. "
            f"Mencari otomatis '{movie.title}' di provider lain..."
        )

        for backup in self.providers:
            if backup.name == primary.name:
                continue
            notify(f"  -> Mencoba failover ke [{backup.name}]...")
            try:
                candidates = backup.search(clean_query)
            except Exception as exc:
                self.debug.log("FAILOVER", f"Search failover [{backup.name}] gagal: {exc}")
                continue

            if not candidates:
                continue

            # Urutkan kandidat berdasarkan kecocokan judul & tahun
            def cand_rank(c: MovieItem) -> tuple[int, int]:
                sim = _title_similarity_score(clean_query, c.title)
                year_penalty = 0 if (not movie.year or not c.year or movie.year == c.year) else 2
                return (sim, year_penalty)

            candidates.sort(key=cand_rank)
            best = candidates[0]
            if _title_similarity_score(clean_query, best.title) >= 20:
                self.debug.log(
                    "FAILOVER",
                    f"[{backup.name}] hasil terdekat '{best.title}' kurang cocok, dilewati.",
                )
                continue

            try:
                backup_streams = self._filter_playable(backup, backup.get_streams(best.url))
            except Exception as exc:
                self.debug.log("FAILOVER", f"Ekstraksi failover [{backup.name}] gagal: {exc}")
                continue

            if backup_streams:
                notify(f"✓ Stream aktif ditemukan di [{backup.name}]: {best.title}")
                return backup_streams, backup.name, best.url

        return [], primary.name, movie.url
