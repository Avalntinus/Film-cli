"""Aggregator multi-provider dengan cache TTL, circuit breaker, search deadline, dan failover otomatis."""

from __future__ import annotations

import re
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, as_completed, wait
from typing import Callable
from urllib.parse import urlparse

from cache import TTLCache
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


class ProviderHealth:
    """Circuit breaker thread-safe agar provider yang down/timeout dilewati sementara."""

    def __init__(
        self,
        *,
        failure_threshold: int = 2,
        cooldown_seconds: float = 300.0,
    ) -> None:
        self.failure_threshold = max(1, failure_threshold)
        self.cooldown_seconds = max(0.0, cooldown_seconds)
        self._lock = threading.Lock()
        self._failures: dict[str, int] = {}
        self._cooldown_until: dict[str, float] = {}

    def is_available(self, name: str) -> bool:
        now = time.monotonic()
        with self._lock:
            until = self._cooldown_until.get(name)
            if until is None:
                return True
            if now >= until:
                self._cooldown_until.pop(name, None)
                self._failures.pop(name, None)
                return True
            return False

    def record_success(self, name: str) -> None:
        with self._lock:
            self._failures.pop(name, None)
            self._cooldown_until.pop(name, None)

    def record_failure(self, name: str) -> bool:
        """Catat kegagalan provider; mengembalikan True jika baru masuk masa cooldown."""
        now = time.monotonic()
        with self._lock:
            count = self._failures.get(name, 0) + 1
            self._failures[name] = count
            if count >= self.failure_threshold:
                self._cooldown_until[name] = now + self.cooldown_seconds
                return True
            return False

    def cooldown_providers(self) -> list[str]:
        now = time.monotonic()
        active: list[str] = []
        with self._lock:
            expired = [k for k, until in self._cooldown_until.items() if now >= until]
            for k in expired:
                self._cooldown_until.pop(k, None)
                self._failures.pop(k, None)
            active = list(self._cooldown_until.keys())
        return active

    def reset(self) -> None:
        with self._lock:
            self._failures.clear()
            self._cooldown_until.clear()


class AutoProvider(BaseProvider):
    """Menggabungkan banyak provider sekaligus dengan cache TTL, circuit breaker, dan failover."""

    name = "auto"

    def __init__(
        self,
        http: HttpClient,
        providers: list[BaseProvider],
        *,
        verify_streams: bool = True,
        search_deadline_s: float = 6.5,
        failure_threshold: int = 2,
        cooldown_seconds: float = 300.0,
        catalog_ttl_s: float = 300.0,
        search_ttl_s: float = 180.0,
        debug: DebugLogger | None = None,
    ) -> None:
        super().__init__(http, debug=debug)
        self.providers = providers
        self.provider_map: dict[str, BaseProvider] = {p.name: p for p in providers}
        self.verify_streams = verify_streams
        self.search_deadline_s = max(0.05, search_deadline_s)
        self.last_search_errors: dict[str, str] = {}
        self.health = ProviderHealth(
            failure_threshold=failure_threshold,
            cooldown_seconds=cooldown_seconds,
        )
        self._catalog_cache: TTLCache[tuple[str, int], list[MovieItem]] = TTLCache(
            ttl_seconds=catalog_ttl_s, max_size=64
        )
        self._genre_cache: TTLCache[tuple[str, str, int], list[MovieItem]] = TTLCache(
            ttl_seconds=catalog_ttl_s, max_size=64
        )
        self._search_cache: TTLCache[tuple[str, int], list[MovieItem]] = TTLCache(
            ttl_seconds=search_ttl_s, max_size=64
        )

    def clear_cache(self) -> None:
        """Hapus semua cache in-memory dan reset cooldown circuit breaker."""
        self._catalog_cache.clear()
        self._genre_cache.clear()
        self._search_cache.clear()
        self.last_search_errors.clear()
        self.health.reset()
        for p in self.providers:
            try:
                p.clear_cache()
            except Exception:
                pass

    def peek_catalog(self, category: str = "trending", page: int = 1) -> list[MovieItem] | None:
        cached = self._catalog_cache.get((category, page))
        return list(cached) if cached is not None else None

    def peek_genre(
        self, genre: str, *, country: str = "All", page: int = 1
    ) -> list[MovieItem] | None:
        key = (genre.strip().lower(), country.strip().lower(), page)
        cached = self._genre_cache.get(key)
        return list(cached) if cached is not None else None

    def peek_search(self, query: str, page: int = 1) -> list[MovieItem] | None:
        key = (query.strip().lower(), page)
        cached = self._search_cache.get(key)
        return list(cached) if cached is not None else None

    def _healthy_providers(self) -> list[BaseProvider]:
        healthy = [p for p in self.providers if self.health.is_available(p.name)]
        # Safety net: jika semua provider sedang cooldown, tetap coba semuanya agar tidak buntu
        return healthy if healthy else list(self.providers)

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
        """Mencari film ke provider sehat secara paralel dengan search deadline & TTL cache."""
        cache_key = (query.strip().lower(), page)
        cached = self._search_cache.get(cache_key)
        if cached is not None:
            self.debug.log("AUTO", f"Search cache hit: '{query}' (page={page})")
            return list(cached)

        self.last_search_errors.clear()
        all_results: list[MovieItem] = []

        active_providers = self._healthy_providers()
        active_names = {p.name for p in active_providers}
        for p in self.providers:
            if p.name not in active_names:
                self.last_search_errors[p.name] = "cooldown (dilewati sementara)"
                self.debug.log("AUTO", f"Provider '{p.name}' sedang cooldown, dilewati")

        def run_one(provider: BaseProvider) -> tuple[str, list[MovieItem], str | None]:
            try:
                try:
                    items = provider.search(query, page=page)  # type: ignore[call-arg]
                except TypeError:
                    items = provider.search(query) if page <= 1 else []
                return provider.name, items, None
            except Exception as exc:
                return provider.name, [], f"{type(exc).__name__}: {exc}"

        pool = ThreadPoolExecutor(max_workers=max(1, len(active_providers)))
        try:
            future_map: dict[Future[tuple[str, list[MovieItem], str | None]], str] = {
                pool.submit(run_one, p): p.name for p in active_providers
            }
            done, not_done = wait(future_map.keys(), timeout=self.search_deadline_s)

            for fut in done:
                pname = future_map[fut]
                try:
                    _, items, err = fut.result()
                except Exception as exc:
                    err = f"{type(exc).__name__}: {exc}"
                    items = []
                if err:
                    self.last_search_errors[pname] = err
                    entered = self.health.record_failure(pname)
                    cd_note = " -> masuk cooldown" if entered else ""
                    self.debug.log("AUTO", f"Provider '{pname}' dilewati (error): {err}{cd_note}")
                else:
                    self.health.record_success(pname)
                    self.debug.log("AUTO", f"Provider '{pname}' mengembalikan {len(items)} hasil")
                    all_results.extend(items)

            for fut in not_done:
                pname = future_map[fut]
                fut.cancel()
                self.last_search_errors[pname] = f"Timeout > {self.search_deadline_s:.1f}s"
                entered = self.health.record_failure(pname)
                cd_note = " -> masuk cooldown" if entered else ""
                self.debug.log(
                    "AUTO",
                    f"Provider '{pname}' melewati deadline {self.search_deadline_s:.1f}s{cd_note}",
                )
        finally:
            # Jangan menunggu thread yang masih hang melewati search_deadline_s
            pool.shutdown(wait=False, cancel_futures=True)

        order_index = {p.name: idx for idx, p in enumerate(self.providers)}
        all_results.sort(
            key=lambda item: (
                _title_similarity_score(query, item.title),
                order_index.get(item.provider, 99),
                item.title.lower(),
            )
        )
        if all_results:
            self._search_cache.set(cache_key, list(all_results))
        return all_results

    def get_catalog(self, category: str = "trending", page: int = 1) -> list[MovieItem]:
        """Mengambil katalog film (trending/indonesia/latest/series/horror_id/anime) dengan cache & failover."""
        cache_key = (category, page)
        cached = self._catalog_cache.get(cache_key)
        if cached is not None:
            self.debug.log("AUTO", f"Catalog cache hit: {category} page={page}")
            return list(cached)

        results: list[MovieItem] = []
        seen_urls: set[str] = set()

        healthy = self._healthy_providers()
        candidates = healthy[:2] if len(healthy) >= 2 else list(healthy)

        def run_cat(p: BaseProvider) -> tuple[str, list[MovieItem], bool]:
            try:
                return p.name, p.get_catalog(category, page=page), True
            except Exception as exc:
                self.debug.log("AUTO", f"Katalog '{category}' di [{p.name}] gagal: {exc}")
                return p.name, [], False

        with ThreadPoolExecutor(max_workers=max(1, len(candidates))) as pool:
            futs = [pool.submit(run_cat, p) for p in candidates]
            by_provider: dict[str, list[MovieItem]] = {}
            for fut in as_completed(futs):
                pname, items, ok = fut.result()
                if ok:
                    self.health.record_success(pname)
                else:
                    self.health.record_failure(pname)
                by_provider[pname] = items

        for p in candidates:
            for it in by_provider.get(p.name, []):
                if it.url not in seen_urls:
                    seen_urls.add(it.url)
                    results.append(it)

        # Failover ke provider sehat sisa jika 2 teratas gagal/kosong
        if not results:
            for p in healthy[2:]:
                try:
                    items = p.get_catalog(category, page=page)
                    self.health.record_success(p.name)
                    if items:
                        results = items
                        break
                except Exception as exc:
                    self.health.record_failure(p.name)
                    self.debug.log("AUTO", f"Fallback katalog [{p.name}] gagal: {exc}")

        if results:
            self._catalog_cache.set(cache_key, list(results))
        return results

    def get_by_genre(
        self, genre: str, *, country: str = "All", page: int = 1
    ) -> list[MovieItem]:
        """Mengambil daftar film berdasarkan genre secara paralel + cache + failover otomatis."""
        cache_key = (genre.strip().lower(), country.strip().lower(), page)
        cached = self._genre_cache.get(cache_key)
        if cached is not None:
            self.debug.log("AUTO", f"Genre cache hit: {genre}/{country} page={page}")
            return list(cached)

        results: list[MovieItem] = []
        seen_urls: set[str] = set()
        healthy = self._healthy_providers()
        candidates = healthy[:3] if len(healthy) >= 3 else list(healthy)

        def run_genre(p: BaseProvider) -> tuple[str, list[MovieItem], bool]:
            try:
                return p.name, p.get_by_genre(genre, country=country, page=page), True
            except Exception as exc:
                self.debug.log("AUTO", f"Genre '{genre}' di [{p.name}] gagal: {exc}")
                return p.name, [], False

        with ThreadPoolExecutor(max_workers=max(1, len(candidates))) as pool:
            futs = [pool.submit(run_genre, p) for p in candidates]
            by_provider: dict[str, list[MovieItem]] = {}
            for fut in as_completed(futs):
                pname, items, ok = fut.result()
                if ok:
                    self.health.record_success(pname)
                else:
                    self.health.record_failure(pname)
                by_provider[pname] = items

        for p in candidates:
            for it in by_provider.get(p.name, []):
                if it.url not in seen_urls:
                    seen_urls.add(it.url)
                    results.append(it)

        if not results:
            for p in healthy[3:]:
                try:
                    items = p.get_by_genre(genre, country=country, page=page)
                    self.health.record_success(p.name)
                    if items:
                        results = items
                        break
                except Exception as exc:
                    self.health.record_failure(p.name)
                    self.debug.log("AUTO", f"Fallback genre [{p.name}] gagal: {exc}")

        if results:
            self._genre_cache.set(cache_key, list(results))
        return results

    def get_details(self, url: str, *, provider_name: str | None = None) -> MovieDetails:
        sub = self.get_subprovider(provider_name, url)
        return sub.get_details(url)

    def _filter_playable(
        self, provider: BaseProvider, streams: list[StreamSource]
    ) -> list[StreamSource]:
        if not streams or not self.verify_streams:
            return streams

        # Kumpulkan 1 stream perwakilan per kombinasi unik (host, stream_type, server_name)
        representatives: dict[str, StreamSource] = {}
        stream_keys: list[tuple[StreamSource, str]] = []
        for st in streams:
            host = urlparse(st.url).netloc.lower()
            cache_key = f"{host}:{st.stream_type}:{st.server_name}"
            stream_keys.append((st, cache_key))
            if cache_key not in representatives:
                representatives[cache_key] = st

        tested_hosts: dict[str, bool] = {}
        if len(representatives) == 1:
            key, rep = next(iter(representatives.items()))
            tested_hosts[key] = is_stream_playable(
                provider.http, rep, timeout=6, debug=self.debug
            )
        else:
            def probe_one(item: tuple[str, StreamSource]) -> tuple[str, bool]:
                k, st = item
                ok = is_stream_playable(provider.http, st, timeout=6, debug=self.debug)
                return k, ok

            with ThreadPoolExecutor(max_workers=min(4, len(representatives))) as pool:
                for k, ok in pool.map(probe_one, representatives.items()):
                    tested_hosts[k] = ok

        return [st for st, key in stream_keys if tested_hosts.get(key, False)]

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
        """Ekstrak stream dari provider utama; jika gagal/mati, otomatis cari ke provider sehat lain."""
        def notify(msg: str) -> None:
            if on_status:
                on_status(msg)
            self.debug.log("FAILOVER", msg)

        primary = self.get_subprovider(movie.provider, movie.url)
        notify(f"Mengekstrak stream dari [{primary.name}]...")
        try:
            primary_streams = self._filter_playable(primary, primary.get_streams(movie.url))
            if primary_streams:
                self.health.record_success(primary.name)
                return primary_streams, primary.name, movie.url
        except Exception as exc:
            self.health.record_failure(primary.name)
            self.debug.log("FAILOVER", f"Error di provider utama '{primary.name}': {exc}")

        clean_query = _clean_match_title(movie.title)
        if not clean_query:
            return [], primary.name, movie.url

        notify(
            f"Provider [{primary.name}] tidak menghasilkan stream aktif. "
            f"Mencari otomatis '{movie.title}' di provider lain..."
        )

        backup_pool = [p for p in self._healthy_providers() if p.name != primary.name]
        if not backup_pool:
            backup_pool = [p for p in self.providers if p.name != primary.name]

        for backup in backup_pool:
            notify(f"  -> Mencoba failover ke [{backup.name}]...")
            try:
                candidates = backup.search(clean_query)
                self.health.record_success(backup.name)
            except Exception as exc:
                self.health.record_failure(backup.name)
                self.debug.log("FAILOVER", f"Search failover [{backup.name}] gagal: {exc}")
                continue

            if not candidates:
                continue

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
                self.health.record_failure(backup.name)
                self.debug.log("FAILOVER", f"Ekstraksi failover [{backup.name}] gagal: {exc}")
                continue

            if backup_streams:
                self.health.record_success(backup.name)
                notify(f"✓ Stream aktif ditemukan di [{backup.name}]: {best.title}")
                return backup_streams, backup.name, best.url

        return [], primary.name, movie.url
