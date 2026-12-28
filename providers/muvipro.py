"""Provider keluarga tema Muvipro WordPress (Ngefilm, Indomax, Savefilm, BlurayUFR)."""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote_plus, urljoin

from cache import TTLCache
from providers.base import (
    BaseProvider,
    DebugLogger,
    EmbedServer,
    EpisodeItem,
    HttpClient,
    HttpResponse,
    MovieDetails,
    MovieItem,
    StreamSource,
    SubtitleTrack,
)
from providers.embed_extractor import EmbedExtractor, sort_subtitles

_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
_CLEAN_PREFIX_RE = re.compile(
    r"^(?:Permalink\s+(?:ke|to):|Nonton(?:\s+Film)?)\s*", re.IGNORECASE
)
_CLEAN_SUFFIX_RE = re.compile(
    r"\s*Sub(?:title)?\s*Indo(?:nesia)?.*$", re.IGNORECASE
)
_WP_SHORTCODE_RE = re.compile(r"\[/?[a-zA-Z0-9_-]+(?:\s+[^\]]*)?\]")


def _clean_synopsis(raw: str) -> str:
    txt = _WP_SHORTCODE_RE.sub(" ", raw or "")
    return re.sub(r"\s+", " ", txt).strip()


def _make_soup(html_text: str):
    from bs4 import BeautifulSoup  # type: ignore

    try:
        return BeautifulSoup(html_text, "lxml")
    except Exception:
        return BeautifulSoup(html_text, "html.parser")


def _clean_title(raw: str) -> str:
    txt = _CLEAN_PREFIX_RE.sub("", raw or "")
    txt = _CLEAN_SUFFIX_RE.sub("", txt)
    return re.sub(r"\s+", " ", txt).strip()


def _abs_url(raw: str, base_url: str) -> str:
    val = (raw or "").strip()
    if not val or val.startswith(("#", "javascript:")):
        return ""
    if val.startswith("//"):
        return f"https:{val}"
    return urljoin(base_url, val)


class MuviproProvider(BaseProvider):
    """Scraper untuk situs film sub-Indo berbasis tema Muvipro (Ngefilm/Indomax/Savefilm/BlurayUFR)."""

    def __init__(
        self,
        name: str,
        http: HttpClient,
        mirrors: list[str],
        *,
        search_path: str = "/?s={query}&post_type[]=post&post_type[]=tv",
        preferred_sub_langs: list[str] | None = None,
        use_playwright: bool = False,
        playwright_timeout_ms: int = 20000,
        debug: DebugLogger | None = None,
    ) -> None:
        super().__init__(http, debug=debug)
        self.name = name
        self.mirrors = [m.rstrip("/") for m in mirrors if m]
        self.active_mirror = self.mirrors[0] if self.mirrors else ""
        self.search_path = search_path
        self.preferred_sub_langs = preferred_sub_langs or [
            "id",
            "ind",
            "indonesia",
            "indonesian",
        ]
        self.extractor = EmbedExtractor(
            http,
            preferred_sub_langs=self.preferred_sub_langs,
            use_playwright=use_playwright,
            playwright_timeout_ms=playwright_timeout_ms,
            debug=self.debug,
        )
        self._details_cache: TTLCache[str, MovieDetails] = TTLCache(
            ttl_seconds=300.0, max_size=96
        )

    def clear_cache(self) -> None:
        self._details_cache.clear()

    def _get_with_failover(self, path: str) -> tuple[str, HttpResponse]:
        if not self.mirrors:
            raise RuntimeError(f"Tidak ada mirror dikonfigurasi untuk provider '{self.name}'.")

        ordered = (
            [self.active_mirror] + [m for m in self.mirrors if m != self.active_mirror]
            if self.active_mirror
            else list(self.mirrors)
        )
        errors: list[str] = []
        for mirror in ordered:
            url = f"{mirror}{path}" if path.startswith("/") else f"{mirror}/{path}"
            self.debug.log(self.name.upper(), f"GET {url}")
            try:
                resp = self.http.get(url, referer=f"{mirror}/", timeout=min(self.http.timeout, 12))
            except Exception as exc:
                errors.append(f"{mirror}: {exc}")
                continue
            if 200 <= resp.status_code < 400 and resp.text.strip():
                # Simpan domain final (berguna untuk redirect seperti idmxl.ink -> akses19.indomax21.xyz)
                from urllib.parse import urlparse

                parsed = urlparse(resp.url)
                if parsed.scheme and parsed.netloc:
                    self.active_mirror = f"{parsed.scheme}://{parsed.netloc}"
                return self.active_mirror, resp
            errors.append(f"{mirror}: HTTP {resp.status_code}")

        raise RuntimeError(f"Provider '{self.name}' gagal: " + "; ".join(errors))

    _CATALOG_PATHS: dict[str, str] = {
        "trending": "/?s=&search=advanced&post_type=movie&orderby=popular",
        "latest": "/",
        "indonesia": "/?s=&search=advanced&post_type=movie&country=indonesia",
        "series": "/?s=&search=advanced&post_type=tv&orderby=date",
        "horror_id": "/genre/horror/",
        "anime": "/genre/animation/",
    }

    def _parse_cards(self, html_text: str, base_url: str) -> list[MovieItem]:
        soup = _make_soup(html_text)
        cards = soup.select(
            "article.item-infinite, article.item, #gmr-main-load article, .gmr-box-content article"
        )
        items: list[MovieItem] = []
        seen: set[str] = set()

        for card in cards:
            link_el = card.select_one(
                "h2.entry-title a, .entry-title a, .content-thumbnail a, a[href]"
            )
            if not link_el:
                continue
            href = _abs_url(str(link_el.get("href", "")), base_url)
            if not href or href in seen:
                continue

            title_node = card.select_one(".entry-title a, .entry-title, h2 a, h2")
            raw_title = (
                title_node.get_text(" ", strip=True)
                if title_node
                else str(link_el.get("title") or "")
            )
            if not raw_title:
                img = card.select_one("img")
                raw_title = str(img.get("alt") or "") if img else ""

            title = _clean_title(raw_title)
            if not title:
                continue

            ym = _YEAR_RE.search(title)
            year = ym.group(1) if ym else ""
            qual_el = card.select_one(".gmr-quality-item a, .gmr-quality-item, .gmr-qual")
            quality = qual_el.get_text(" ", strip=True) if qual_el else ""
            if not quality and ("/tv/" in href or card.select_one(".gmr-numbeps")):
                quality = "Series"
            rat_el = card.select_one(".gmr-rating-item")
            rating = rat_el.get_text(" ", strip=True) if rat_el else ""
            img_el = card.select_one(".content-thumbnail img, img")
            poster = ""
            if img_el:
                raw_img = (
                    img_el.get("data-src")
                    or img_el.get("data-lazy-src")
                    or img_el.get("src")
                    or ""
                )
                poster = _abs_url(str(raw_img), base_url)

            seen.add(href)
            items.append(
                MovieItem(
                    title=title,
                    url=href,
                    year=year,
                    quality=quality,
                    rating=rating,
                    poster=poster,
                    provider=self.name,
                    playability="medium",
                    playability_note="Server embed (perlu cek saat dibuka)",
                )
            )
        return items

    def get_catalog(self, category: str = "latest", page: int = 1) -> list[MovieItem]:
        path = self._CATALOG_PATHS.get(category, "/")
        if page > 1:
            if path.startswith("/?"):
                path = f"/page/{page}{path}"
            else:
                path = f"{path.rstrip('/')}/page/{page}/"
        base_url, resp = self._get_with_failover(path)
        items = self._parse_cards(resp.text, base_url)
        self.debug.log(self.name.upper(), f"Katalog '{category}' -> {len(items)} film")
        return items

    _GENRE_SLUGS: dict[str, str] = {
        "action": "action",
        "aksi": "action",
        "comedy": "comedy",
        "komedi": "comedy",
        "horror": "horror",
        "horor": "horror",
        "drama": "drama",
        "romance": "romance",
        "romantis": "romance",
        "thriller": "thriller",
        "sci-fi": "sci-fi",
        "scifi": "sci-fi",
        "animation": "animation",
        "animasi": "animation",
        "anime": "anime",
        "adventure": "adventure",
        "petualangan": "adventure",
        "crime": "crime",
        "kriminal": "crime",
        "fantasy": "fantasy",
        "fantasi": "fantasy",
        "mystery": "mystery",
        "misteri": "mystery",
    }

    def get_by_genre(
        self, genre: str, *, country: str = "All", page: int = 1
    ) -> list[MovieItem]:
        slug = self._GENRE_SLUGS.get(
            genre.strip().lower(), re.sub(r"\s+", "-", genre.strip().lower())
        )
        prefix = "category" if self.name == "indomax" else "genre"
        path = f"/{prefix}/{slug}/" if page <= 1 else f"/{prefix}/{slug}/page/{page}/"
        base_url, resp = self._get_with_failover(path)
        items = self._parse_cards(resp.text, base_url)
        self.debug.log(self.name.upper(), f"Genre '{slug}' -> {len(items)} film")
        return items

    def search(self, query: str, page: int = 1) -> list[MovieItem]:
        path = self.search_path.format(query=quote_plus(query.strip()))
        if page > 1:
            if path.startswith("/?"):
                path = f"/page/{page}{path}"
            else:
                path = f"{path.rstrip('/')}/page/{page}/"
        base_url, resp = self._get_with_failover(path)
        items = self._parse_cards(resp.text, base_url)
        self.debug.log(self.name.upper(), f"Pencarian '{query}' (page={page}) -> {len(items)} hasil")
        return items

    def _extract_iframes_from_soup(self, soup, page_url: str) -> list[str]:
        urls: list[str] = []
        for iframe in soup.select(
            ".gmr-embed-responsive iframe, .gmr-pagi-player iframe, "
            "#muvipro_player_content_id iframe, .player-embed iframe"
        ):
            src = (
                iframe.get("data-litespeed-src")
                or iframe.get("data-src")
                or iframe.get("src")
                or ""
            )
            full = _abs_url(str(src), page_url)
            if full and full.startswith("http") and "youtube.com" not in full.lower():
                if full not in urls:
                    urls.append(full)
        return urls

    def get_details(self, url: str) -> MovieDetails:
        cached = self._details_cache.get(url)
        if cached is not None:
            self.debug.log(self.name.upper(), f"Detail cache hit: {url}")
            return cached

        resp = self.http.get(
            url,
            referer=f"{self.active_mirror}/" if self.active_mirror else "",
            timeout=10,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Gagal membuka {url}: HTTP {resp.status_code}")

        page_url = resp.url or url
        soup = _make_soup(resp.text)

        raw_title = (
            soup.select_one("h1.entry-title, h1").get_text(" ", strip=True)
            if soup.select_one("h1.entry-title, h1")
            else page_url
        )
        title = _clean_title(raw_title)
        ym = _YEAR_RE.search(raw_title)
        year = ym.group(1) if ym else ""

        poster = ""
        og_img = soup.select_one("meta[property='og:image']")
        if og_img and og_img.get("content"):
            poster = _abs_url(str(og_img.get("content")), page_url)
        if not poster:
            img_el = soup.select_one("figure.pull-left img, .gmr-movie-data img, .content-thumbnail img")
            if img_el:
                poster = _abs_url(str(img_el.get("data-src") or img_el.get("src") or ""), page_url)

        synopsis = ""
        for p_node in soup.select(".entry-content p, [itemprop='description'] p"):
            txt = _clean_synopsis(p_node.get_text(" ", strip=True))
            if txt and not txt.lower().startswith("download"):
                synopsis = txt
                break
        if not synopsis:
            og_desc = soup.select_one("meta[property='og:description']")
            if og_desc and og_desc.get("content"):
                synopsis = _clean_synopsis(str(og_desc.get("content")))

        genres = [
            g.get_text(" ", strip=True)
            for g in soup.select(".gmr-moviedata a[href*='/genre/'], .gmr-moviedata a[rel='category tag']")
            if g.get_text(" ", strip=True)
        ]
        rat_el = soup.select_one("[itemprop='ratingValue'], .gmr-rating-item")
        rating = rat_el.get_text(" ", strip=True) if rat_el else ""

        # Episode list jika serial TV
        episodes: list[EpisodeItem] = []
        seen_ep: set[str] = set()
        for idx, a in enumerate(soup.select(".gmr-listseries a[href*='/eps/'], .vid-episodes a[href]"), start=1):
            ep_url = _abs_url(str(a.get("href", "")), page_url)
            if not ep_url or ep_url == page_url or ep_url in seen_ep:
                continue
            seen_ep.add(ep_url)
            label = _clean_title(a.get_text(" ", strip=True) or str(a.get("title") or f"Episode {idx}"))
            sm = re.search(r"S(\d+)\s*Eps?\s*(\d+)", label, re.IGNORECASE)
            em = re.search(r"Eps?(?:isode)?\s*(\d+)", label, re.IGNORECASE)
            episodes.append(
                EpisodeItem(
                    title=label or f"Episode {idx}",
                    url=ep_url,
                    season=int(sm.group(1)) if sm else 1,
                    episode=int(sm.group(2)) if sm else (int(em.group(1)) if em else idx),
                )
            )

        # Kumpulkan semua iframe dari halaman utama + tab ?player=N
        servers: list[EmbedServer] = []
        seen_embeds: set[str] = set()

        def add_embeds(embeds: list[str], tab_name: str) -> None:
            for emb in embeds:
                if emb not in seen_embeds:
                    seen_embeds.add(emb)
                    host = emb.split("/")[2] if "://" in emb else emb
                    servers.append(
                        EmbedServer(
                            name=f"{tab_name} ({host})",
                            url=emb,
                            headers={"Referer": page_url},
                        )
                    )

        add_embeds(self._extract_iframes_from_soup(soup, page_url), "Player 1")

        # Tab server tambahan (?player=2, ?player=3, dst.) diambil secara paralel
        tab_urls: list[tuple[str, str]] = []
        for idx, a in enumerate(soup.select(".muvipro-player-tabs a[href]"), start=1):
            href = _abs_url(str(a.get("href", "")), page_url)
            label = a.get_text(" ", strip=True) or f"Player {idx}"
            if href and href != page_url and "player=" in href and all(href != u for _, u in tab_urls):
                tab_urls.append((label, href))

        if tab_urls:
            tabs_slice = tab_urls[:5]

            def fetch_tab(item: tuple[str, str]) -> tuple[str, list[str]]:
                lbl, t_url = item
                try:
                    tab_resp = self.http.get(t_url, referer=page_url, timeout=8)
                    if tab_resp.status_code < 400:
                        tab_soup = _make_soup(tab_resp.text)
                        return lbl, self._extract_iframes_from_soup(tab_soup, t_url)
                except Exception as exc:
                    self.debug.log(self.name.upper(), f"Gagal membuka tab {t_url}: {exc}")
                return lbl, []

            with ThreadPoolExecutor(max_workers=min(4, len(tabs_slice))) as pool:
                tab_results = list(pool.map(fetch_tab, tabs_slice))
            for lbl, embeds in tab_results:
                add_embeds(embeds, lbl)

        self.debug.log(
            self.name.upper(),
            f"Detail '{title}': {len(servers)} iframe server, {len(episodes)} episode",
        )
        # Hanya host yang terbukti stabil mengembalikan stream aktif tanpa JS berat/404
        known_good_hosts: tuple[str, ...] = (
            "vidara.",
            "imaxstreams",
            "ryderjet",
        )
        if self.extractor.use_playwright:
            known_good_hosts = known_good_hosts + ("vidhide.org",)
        good_servers = [
            s for s in servers if any(h in s.url.lower() for h in known_good_hosts)
        ]
        if not servers and not episodes:
            playability = "low"
            playability_note = "Tidak ada server embed ditemukan (akan failover otomatis)"
        elif good_servers:
            host = good_servers[0].url.split("/")[2] if "://" in good_servers[0].url else "embed"
            playability = "high"
            playability_note = f"Peluang tinggi • {len(servers)} server (ada {host})"
        else:
            playability = "medium"
            playability_note = f"Peluang sedang • {len(servers)} server embed ditemukan"

        details = MovieDetails(
            title=title,
            url=page_url,
            year=year,
            rating=rating,
            synopsis=synopsis,
            poster=poster,
            genres=genres,
            servers=servers,
            episodes=episodes,
            playability=playability,
            playability_note=playability_note,
        )
        self._details_cache.set(url, details)
        if page_url != url:
            self._details_cache.set(page_url, details)
        return details

    def get_streams_from_server(
        self,
        server: EmbedServer,
        *,
        page_referer: str = "",
        extra_subtitles: list[SubtitleTrack] | None = None,
        allow_playwright: bool | None = None,
    ) -> list[StreamSource]:
        streams = self.extractor.extract(
            server.url,
            server_name=f"{self.name}:{server.name}",
            referer=server.headers.get("Referer") or page_referer,
            use_playwright=allow_playwright,
        )

        for s in streams:
            if extra_subtitles:
                s.subtitles = sort_subtitles(
                    s.subtitles + list(extra_subtitles), self.preferred_sub_langs
                )
        return streams

    def get_streams(self, url: str) -> list[StreamSource]:
        # Reuse cached details & server list agar tidak fetch ulang halaman detail + ?player=N
        details = self.get_details(url)
        if not details.servers:
            return []

        all_streams: list[StreamSource] = []
        seen: set[str] = set()

        def add_unique(extracted: list[StreamSource]) -> None:
            for st in extracted:
                if st.url not in seen:
                    seen.add(st.url)
                    all_streams.append(st)

        # Fase 1: Ekstraksi statis paralel ke seluruh server (tanpa Playwright agar super cepat)
        def extract_static(srv: EmbedServer) -> list[StreamSource]:
            try:
                return self.get_streams_from_server(
                    srv,
                    page_referer=details.url,
                    extra_subtitles=details.subtitles,
                    allow_playwright=False,
                )
            except Exception as exc:
                self.debug.log(self.name.upper(), f"Ekstraksi statis {srv.name} gagal: {exc}")
                return []

        with ThreadPoolExecutor(max_workers=min(4, len(details.servers))) as pool:
            for res_list in pool.map(extract_static, details.servers):
                add_unique(res_list)

        # Fase 2: Jika ekstraksi statis kosong & Playwright aktif, coba Playwright secara berurutan
        if not all_streams and self.extractor.use_playwright:
            for srv in details.servers[:2]:
                try:
                    pw_streams = self.extractor.extract_with_playwright(
                        srv.url,
                        server_name=f"{self.name}:{srv.name}",
                        referer=srv.headers.get("Referer") or details.url,
                    )
                    for st in pw_streams:
                        if details.subtitles:
                            st.subtitles = sort_subtitles(
                                st.subtitles + list(details.subtitles),
                                self.preferred_sub_langs,
                            )
                        if st.stream_type == "hls" and st.quality == "auto":
                            add_unique(self.extractor.expand_hls_variants(st))
                        else:
                            add_unique([st])
                    if all_streams:
                        break
                except Exception as exc:
                    self.debug.log(self.name.upper(), f"Playwright {srv.name} gagal: {exc}")

        return all_streams
