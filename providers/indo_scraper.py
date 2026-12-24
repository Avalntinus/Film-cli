"""Scraper modular untuk situs streaming film Indonesia / sub-Indo.

Semua CSS selector dipisahkan secara terstruktur di konstanta SELECTORS di bawah
agar mudah disesuaikan kapan saja saat domain mirror atau struktur HTML berubah.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote_plus, urljoin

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

# ==============================================================================
# KONFIGURASI SELECTOR HTML — UBAH DI SINI JIKA STRUKTUR DOMAIN MIRROR BERUBAH
# ==============================================================================
# Mendukung format umum situs streaming film sub-Indo (WordPress/DooPlay/Muvi/LK21).
# Anda bisa menaruh beberapa selector dipisahkan koma (CSS fallback) di tiap key.

SELECTORS: dict[str, Any] = {
    # 1. Pencarian film (halaman hasil search)
    "search": {
        # Path pencarian relatif terhadap mirror di config.json (placeholder: {query})
        "path_template": "/?s={query}",
        # Elemen kartu setiap hasil film
        "item": "article.item, div.result-item, div.ml-item, article.box, div.grid-item",
        # Judul film di dalam kartu
        "title": "h2.entry-title, h3.title, .title a, .mli-info h2, a[title]",
        # Link menuju halaman detail film
        "link": "a.poster, .title a, h2 a, h3 a, a[href]",
        # Tahun rilis (opsional)
        "year": ".year, span.year, .metadata span.year, .release-year",
        # Kualitas video (mis. HD, WEB-DL, BluRay, 1080p)
        "quality": ".quality, span.quality, .mli-quality, .label-quality",
        # Rating IMDb/situs (opsional)
        "rating": ".rating, span.rating, .imdb, .score",
        # URL poster (opsional)
        "poster": "img",
    },
    # 2. Halaman detail film
    "detail": {
        "title": "h1.entry-title, h1.movie-title, .sheader .data h1, h1",
        "year": ".sheader .data .date, .movie-year, span.year",
        "rating": ".starstruck-rating .dt_rating_vgs, .rating-value, .imdb-rating",
        "synopsis": ".wp-content p, .synopsis, .description, .entry-content p",
        "genres": ".sgeneros a, .genres a, a[rel='category tag']",
        # Opsional: daftar episode jika halaman merupakan serial/drakor
        "episode_item": "ul.episodios li, .episode-list li, .gmr-listseries a",
        "episode_link": "a[href]",
    },
    # 3. Daftar server / iframe player di halaman detail
    "player": {
        # Elemen iframe langsung di halaman
        "iframe": (
            ".player-embed iframe, #player iframe, .video-player iframe, "
            ".dooplay_player iframe, .embed-responsive iframe, iframe[src], iframe[data-src]"
        ),
        # Tab / tombol pilihan server (statis dengan data-url atau AJAX DooPlay)
        "server_tab": (
            "ul#playeroptionsul li.dooplay_player_option, "
            ".server-list a, .server-list button, .player-servers a, "
            ".muvipro-player-tabs a, select#server-select option"
        ),
        # Atribut HTML yang biasa menyimpan URL embed langsung pada tab/tombol server
        "server_url_attrs": (
            "data-url",
            "data-embed",
            "data-iframe",
            "data-src",
            "data-video",
            "value",
            "href",
        ),
        # Endpoint AJAX standar WordPress/DooPlay (dipakai jika tab memiliki data-post & data-nume)
        "ajax_endpoint": "/wp-admin/admin-ajax.php",
        "ajax_action": "doo_player_ajax",
    },
    # 4. Link subtitle (.srt / .vtt) di halaman detail atau sekitar player
    "subtitle": {
        "track_elements": "track[src]",
        "download_links": (
            "a[href$='.srt'], a[href$='.vtt'], a[href*='.srt?'], a[href*='.vtt?'], "
            ".subtitle-links a, a.subtitle-download"
        ),
    },
}

_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")


def _make_soup(html_text: str):
    """Membuat objek BeautifulSoup (prioritas parser lxml, fallback html.parser)."""
    try:
        from bs4 import BeautifulSoup  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "beautifulsoup4 belum terpasang. Jalankan: pip install -r requirements.txt"
        ) from exc

    try:
        return BeautifulSoup(html_text, "lxml")
    except Exception:
        return BeautifulSoup(html_text, "html.parser")


def _first_text(node, css_selector: str) -> str:
    if not css_selector:
        return ""
    found = node.select_one(css_selector)
    if not found:
        return ""
    text = found.get_text(" ", strip=True)
    if not text and found.has_attr("title"):
        return str(found["title"]).strip()
    return text


def _normalize_href(raw: str, base_url: str) -> str:
    val = (raw or "").strip()
    if not val or val.startswith(("#", "javascript:")):
        return ""
    if val.startswith("//"):
        return f"https:{val}"
    return urljoin(base_url, val)


class IndoScraper(BaseProvider):
    """Provider scraper generik untuk situs film Indonesia & sub-Indo."""

    name = "indo_scraper"

    def __init__(
        self,
        http: HttpClient,
        mirrors: list[str],
        *,
        selectors: dict[str, Any] | None = None,
        preferred_sub_langs: list[str] | None = None,
        use_playwright: bool = False,
        playwright_timeout_ms: int = 20000,
        debug: DebugLogger | None = None,
    ) -> None:
        super().__init__(http, debug=debug)
        self.mirrors = [m.rstrip("/") for m in mirrors if m]
        self.active_mirror: str = self.mirrors[0] if self.mirrors else ""
        self.selectors = selectors or SELECTORS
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

    def _request_with_mirror_failover(self, path: str) -> tuple[str, HttpResponse]:
        """Mencoba setiap mirror di config.json secara berurutan sampai ada yang merespons 2xx."""
        if not self.mirrors:
            raise RuntimeError(
                "Daftar 'mirrors' di config.json masih kosong. Tambahkan minimal satu URL mirror aktif."
            )

        ordered = (
            [self.active_mirror] + [m for m in self.mirrors if m != self.active_mirror]
            if self.active_mirror
            else list(self.mirrors)
        )
        errors: list[str] = []

        for mirror in ordered:
            url = f"{mirror}{path}" if path.startswith("/") else f"{mirror}/{path}"
            self.debug.log("MIRROR", f"Mencoba mirror: {mirror}")
            try:
                resp = self.http.get(url, referer=f"{mirror}/")
            except Exception as exc:
                msg = f"{mirror} -> {type(exc).__name__}: {exc}"
                self.debug.log("MIRROR", f"Gagal: {msg}")
                errors.append(msg)
                continue

            if 200 <= resp.status_code < 400 and resp.text.strip():
                self.active_mirror = mirror
                return mirror, resp

            msg = f"{mirror} -> HTTP {resp.status_code}"
            self.debug.log("MIRROR", f"Lewati mirror: {msg}")
            errors.append(msg)

        raise RuntimeError(
            "Semua mirror gagal diakses:\n  - " + "\n  - ".join(errors)
        )

    def search(self, query: str) -> list[MovieItem]:
        """Mencari film di mirror aktif berdasarkan query."""
        sel = self.selectors["search"]
        path = sel["path_template"].format(query=quote_plus(query.strip()))
        mirror, resp = self._request_with_mirror_failover(path)
        return self.parse_search_results(resp.text, base_url=resp.url or mirror)

    def parse_search_results(self, html_text: str, base_url: str) -> list[MovieItem]:
        """Mem-parsing HTML hasil pencarian menjadi daftar MovieItem."""
        sel = self.selectors["search"]
        soup = _make_soup(html_text)
        cards = soup.select(sel["item"])
        self.debug.log("SEARCH", f"Menemukan {len(cards)} kandidat kartu hasil di {base_url}")

        items: list[MovieItem] = []
        seen_urls: set[str] = set()

        for card in cards:
            link_el = card.select_one(sel["link"])
            if not link_el:
                continue
            href = _normalize_href(str(link_el.get("href", "")), base_url)
            if not href or href in seen_urls:
                continue

            title = _first_text(card, sel["title"])
            if not title:
                title = str(link_el.get("title") or link_el.get_text(" ", strip=True)).strip()
            if not title:
                continue

            year = _first_text(card, sel["year"])
            if not year:
                ym = _YEAR_RE.search(title)
                if ym:
                    year = ym.group(1)

            quality = _first_text(card, sel["quality"])
            rating = _first_text(card, sel["rating"])

            poster = ""
            img_el = card.select_one(sel["poster"])
            if img_el:
                poster = _normalize_href(
                    str(img_el.get("data-src") or img_el.get("src") or ""), base_url
                )

            seen_urls.add(href)
            items.append(
                MovieItem(
                    title=title,
                    url=href,
                    year=year,
                    quality=quality,
                    rating=rating,
                    poster=poster,
                    provider=self.name,
                )
            )

        self.debug.log("SEARCH", f"Total hasil valid: {len(items)}")
        return items

    def get_details(self, url: str) -> MovieDetails:
        """Mengambil detail film, daftar server embed/iframe, episode (jika ada), dan subtitle."""
        resp = self.http.get(url, referer=f"{self.active_mirror}/" if self.active_mirror else "")
        if resp.status_code >= 400:
            raise RuntimeError(f"Gagal membuka halaman film ({url}): HTTP {resp.status_code}")
        return self.parse_details(resp.text, page_url=resp.url or url)

    def parse_details(self, html_text: str, page_url: str) -> MovieDetails:
        """Mem-parsing halaman detail film untuk metadata, daftar iframe/server, dan subtitle."""
        d_sel = self.selectors["detail"]
        p_sel = self.selectors["player"]
        s_sel = self.selectors["subtitle"]
        soup = _make_soup(html_text)

        title = _first_text(soup, d_sel["title"]) or page_url
        year_raw = _first_text(soup, d_sel["year"])
        ym = _YEAR_RE.search(year_raw) or _YEAR_RE.search(title)
        year = ym.group(1) if ym else year_raw

        rating = _first_text(soup, d_sel["rating"])
        synopsis = _first_text(soup, d_sel["synopsis"])
        genres = [
            g.get_text(" ", strip=True)
            for g in soup.select(d_sel["genres"])
            if g.get_text(" ", strip=True)
        ]

        # 1. Daftar episode jika halaman adalah serial
        episodes: list[EpisodeItem] = []
        seen_ep: set[str] = set()
        for ep_node in soup.select(d_sel["episode_item"]):
            a_tag = ep_node if ep_node.name == "a" else ep_node.select_one(d_sel["episode_link"])
            if not a_tag:
                continue
            ep_url = _normalize_href(str(a_tag.get("href", "")), page_url)
            ep_title = a_tag.get_text(" ", strip=True) or ep_node.get_text(" ", strip=True)
            if ep_url and ep_url != page_url and ep_url not in seen_ep:
                seen_ep.add(ep_url)
                episodes.append(EpisodeItem(title=ep_title, url=ep_url))

        # 2. Daftar server embed & iframe
        servers: list[EmbedServer] = []
        seen_server_urls: set[str] = set()

        def add_server(name: str, raw_embed_url: str, quality: str = "") -> None:
            embed_url = _normalize_href(raw_embed_url, page_url)
            if not embed_url or not embed_url.startswith("http"):
                return
            if embed_url in seen_server_urls:
                return
            seen_server_urls.add(embed_url)
            servers.append(
                EmbedServer(
                    name=name.strip() or f"Server {len(servers) + 1}",
                    url=embed_url,
                    quality=quality.strip(),
                    headers={"Referer": page_url},
                )
            )

        # 2a. Iframe langsung pada halaman
        iframes = soup.select(p_sel["iframe"])
        self.debug.log("DETAIL", f"Menemukan {len(iframes)} elemen <iframe> pada {page_url}")
        for idx, iframe in enumerate(iframes, start=1):
            src = (
                iframe.get("data-src")
                or iframe.get("data-litespeed-src")
                or iframe.get("src")
                or ""
            )
            if src:
                self.debug.log("IFRAME", f"  #{idx}: {src}")
                add_server(f"Iframe {idx}", str(src))

        # 2b. Tombol / tab server player (statis maupun AJAX DooPlay)
        tabs = soup.select(p_sel["server_tab"])
        self.debug.log("DETAIL", f"Menemukan {len(tabs)} tab/tombol server")
        for idx, tab in enumerate(tabs, start=1):
            label = tab.get_text(" ", strip=True) or f"Server {idx}"
            quality = str(tab.get("data-quality") or tab.get("data-res") or "")

            # Cek atribut URL embed statis
            found_url = ""
            for attr in p_sel["server_url_attrs"]:
                val = tab.get(attr)
                if val and str(val).strip().startswith(("http", "//", "/")):
                    candidate = str(val).strip()
                    if candidate != page_url:
                        found_url = candidate
                        break

            if found_url:
                self.debug.log("IFRAME", f"  Tab [{label}]: {found_url}")
                add_server(label, found_url, quality=quality)
                continue

            # Cek pola AJAX DooPlay (data-post, data-nume, data-type)
            post_id = tab.get("data-post")
            nume = tab.get("data-nume")
            ptype = tab.get("data-type") or "movie"
            if post_id and nume and str(nume).lower() != "trailer":
                ajax_embed = self._resolve_dooplay_ajax(
                    page_url, str(post_id), str(nume), str(ptype)
                )
                if ajax_embed:
                    self.debug.log("IFRAME", f"  AJAX Tab [{label}]: {ajax_embed}")
                    add_server(label, ajax_embed, quality=quality)

        # 3. Subtitle langsung pada halaman detail
        subtitles = self._parse_page_subtitles(soup, page_url, s_sel)

        return MovieDetails(
            title=title,
            url=page_url,
            year=year,
            rating=rating,
            synopsis=synopsis,
            genres=genres,
            servers=servers,
            episodes=episodes,
            subtitles=subtitles,
        )

    def _resolve_dooplay_ajax(
        self, page_url: str, post_id: str, nume: str, ptype: str
    ) -> str:
        """Memanggil admin-ajax.php (DooPlay/WordPress) untuk mengambil URL iframe server."""
        p_sel = self.selectors["player"]
        ajax_url = urljoin(page_url, p_sel["ajax_endpoint"])
        try:
            resp = self.http.post(
                ajax_url,
                data={
                    "action": p_sel["ajax_action"],
                    "post": post_id,
                    "nume": nume,
                    "type": ptype,
                },
                referer=page_url,
                headers={"X-Requested-With": "XMLHttpRequest"},
            )
        except Exception as exc:
            self.debug.log("AJAX", f"Gagal resolve AJAX player ({post_id}/{nume}): {exc}")
            return ""

        if resp.status_code >= 400 or not resp.text.strip():
            return ""

        body = resp.text.strip()
        # Kadang berbentuk JSON {"embed_url": "..."} atau HTML <iframe>
        if body.startswith("{"):
            try:
                data = json.loads(body)
                embed = data.get("embed_url") or data.get("url") or ""
                if isinstance(embed, str) and embed:
                    if "<iframe" in embed.lower():
                        m = re.search(r'src=["\']([^"\']+)["\']', embed, re.IGNORECASE)
                        return m.group(1) if m else ""
                    return embed
            except json.JSONDecodeError:
                pass

        m = re.search(r'src=["\']([^"\']+)["\']', body, re.IGNORECASE)
        return m.group(1) if m else ""

    def _parse_page_subtitles(
        self, soup, page_url: str, s_sel: dict[str, Any]
    ) -> list[SubtitleTrack]:
        subs: list[SubtitleTrack] = []
        for track in soup.select(s_sel["track_elements"]):
            src = _normalize_href(str(track.get("src", "")), page_url)
            if src:
                lang = str(track.get("srclang") or "id").lower()
                label = str(track.get("label") or lang or "Indonesia")
                subs.append(SubtitleTrack(url=src, language=lang, label=label))

        for link in soup.select(s_sel["download_links"]):
            href = _normalize_href(str(link.get("href", "")), page_url)
            if href and re.search(r"\.(?:srt|vtt|ass)(?:\?|$)", href, re.IGNORECASE):
                label = link.get_text(" ", strip=True) or "Indonesia"
                lang = "id" if any(k in label.lower() for k in ("ind", "id")) else "und"
                subs.append(SubtitleTrack(url=href, language=lang, label=label))

        return sort_subtitles(subs, self.preferred_sub_langs)

    def get_streams_from_server(
        self,
        server: EmbedServer,
        *,
        page_referer: str = "",
        extra_subtitles: list[SubtitleTrack] | None = None,
    ) -> list[StreamSource]:
        """Mengekstrak URL stream langsung (.m3u8/.mp4) dari satu EmbedServer."""
        referer = server.headers.get("Referer") or page_referer
        streams = self.extractor.extract(
            server.url,
            server_name=server.name,
            referer=referer,
            extra_headers={k: v for k, v in server.headers.items() if k.lower() != "referer"},
        )
        for s in streams:
            if server.quality and s.quality == "auto":
                s.quality = server.quality
            if extra_subtitles:
                s.subtitles = sort_subtitles(
                    s.subtitles + list(extra_subtitles), self.preferred_sub_langs
                )
        return streams

    def get_streams(self, url: str) -> list[StreamSource]:
        """Mengambil semua stream langsung dari URL halaman film atau URL embed."""
        # Jika URL sudah merupakan embed langsung (.m3u8/.mp4 atau domain embed terpisah),
        # tetap periksa apakah itu halaman detail dengan server list.
        if re.search(r"\.(?:m3u8|mp4)(?:\?|$)", url, re.IGNORECASE):
            return self.extractor.extract(url, server_name="Direct", referer=url)

        details = self.get_details(url)
        all_streams: list[StreamSource] = []
        seen_urls: set[str] = set()

        for server in details.servers:
            extracted = self.get_streams_from_server(
                server,
                page_referer=details.url,
                extra_subtitles=details.subtitles,
            )
            for stream in extracted:
                if stream.url not in seen_urls:
                    seen_urls.add(stream.url)
                    all_streams.append(stream)

        # Fallback: coba ekstrak stream langsung dari HTML halaman detail jika tidak ada iframe
        if not all_streams:
            resp = self.http.get(details.url)
            direct_streams, direct_subs, _ = self.extractor.extract_from_html(
                resp.text,
                details.url,
                server_name="Direct Page",
                referer=details.url,
            )
            for s in direct_streams:
                s.subtitles = sort_subtitles(
                    s.subtitles + direct_subs + details.subtitles,
                    self.preferred_sub_langs,
                )
                if s.url not in seen_urls:
                    seen_urls.add(s.url)
                    all_streams.append(s)

        return all_streams
