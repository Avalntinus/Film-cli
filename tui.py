"""Antarmuka TUI layar penuh berbasis Textual untuk film-cli (Linux, Windows, macOS, Termux)."""

from __future__ import annotations

from typing import Any

from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Footer, Header, Input, Label, ListItem, ListView, Select, Static

from config_loader import AppConfig
from history import HistoryEntry, HistoryStore, format_timestamp
from platform_utils import detect_platform, platform_label
from player import download_stream, play_stream
from providers import create_provider
from providers.auto import AutoProvider
from providers.base import (
    BaseProvider,
    DebugLogger,
    EpisodeItem,
    MovieDetails,
    MovieItem,
    StreamSource,
    SubtitleTrack,
)
from watchlist import WatchlistStore

_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("trending", "1:Trending"),
    ("indonesia", "2:Film Indo"),
    ("latest", "3:Terbaru"),
    ("series", "4:Series"),
    ("horror_id", "5:Horor"),
    ("watchlist", "6:Watchlist"),
    ("history", "7:Riwayat"),
)

_QUALITY_OPTIONS: list[tuple[str, str]] = [
    ("1080p", "1080p"),
    ("720p", "720p"),
    ("480p", "480p"),
    ("360p", "360p"),
    ("Terbaik (best)", "best"),
]

_GENRE_OPTIONS: list[tuple[str, str]] = [
    ("Semua Genre", "all"),
    ("Action", "Action"),
    ("Comedy", "Comedy"),
    ("Horror", "Horror"),
    ("Drama", "Drama"),
    ("Romance", "Romance"),
    ("Thriller", "Thriller"),
    ("Sci-Fi", "Sci-Fi"),
    ("Animation", "Animation"),
    ("Adventure", "Adventure"),
    ("Crime", "Crime"),
    ("Fantasy", "Fantasy"),
    ("Mystery", "Mystery"),
]


class MovieRow(ListItem):
    """Satu baris film / riwayat di daftar hasil TUI."""

    def __init__(self, movie: MovieItem, extra_badge: str = "") -> None:
        self.movie = movie
        self.extra_badge = extra_badge
        super().__init__()

    def compose(self) -> ComposeResult:
        prov = f"[bold cyan]\\[{self.movie.provider}][/] " if self.movie.provider else ""
        meta_parts: list[str] = []
        if self.movie.year:
            meta_parts.append(self.movie.year)
        if self.movie.quality:
            meta_parts.append(self.movie.quality)
        if self.movie.rating:
            meta_parts.append(f"★ {self.movie.rating}")
        if self.extra_badge:
            meta_parts.append(self.extra_badge)
        meta = f" [dim]({' • '.join(meta_parts)})[/]" if meta_parts else ""
        yield Static(f"{prov}[bold]{self.movie.title}[/]{meta}", markup=True)


class FilmTuiApp(App[None]):
    """Aplikasi TUI layar penuh untuk mencari, browse, dan memutar film lintas platform."""

    TITLE = "film-cli"
    CSS = """
    Screen {
        background: #0f1218;
        color: #e5e7eb;
    }

    Header {
        background: #161b24;
        color: #f59e0b;
    }

    #top-bar {
        height: 3;
        padding: 0 1;
        margin-top: 1;
        align: left middle;
    }

    #search-input {
        width: 1fr;
        margin-right: 1;
        background: #181d27;
        border: tall #2d3648;
    }

    #search-input:focus {
        border: tall #f59e0b;
    }

    #btn-search {
        min-width: 10;
        margin-right: 1;
        background: #f59e0b;
        color: #111318;
        text-style: bold;
    }

    #genre-select {
        width: 18;
        margin-right: 1;
    }

    #quality-select {
        width: 16;
    }

    #category-bar {
        height: 3;
        padding: 0 1;
        overflow-x: auto;
    }

    .cat-btn {
        min-width: 11;
        margin-right: 1;
        background: #1b2230;
        color: #cbd5e1;
        border: none;
    }

    .cat-btn.active {
        background: #f59e0b;
        color: #111318;
        text-style: bold;
    }

    #main-body {
        height: 1fr;
        padding: 0 1;
    }

    #list-pane {
        width: 58%;
        height: 1fr;
        border: round #2b3446;
        background: #141821;
        margin-right: 1;
    }

    #list-header {
        background: #1a202d;
        color: #94a3b8;
        padding: 0 1;
        height: 1;
        text-style: bold;
    }

    #movie-list {
        height: 1fr;
        background: #141821;
    }

    ListItem {
        padding: 0 1;
    }

    ListItem.--highlight {
        background: #243047;
    }

    #detail-pane {
        width: 42%;
        height: 1fr;
        border: round #2b3446;
        background: #141821;
        padding: 1 2;
    }

    #detail-title {
        text-style: bold;
        color: #f8fafc;
        margin-bottom: 1;
    }

    #detail-meta {
        color: #fbbf24;
        margin-bottom: 1;
    }

    #detail-resume {
        color: #34d399;
        margin-bottom: 1;
    }

    #synopsis-scroll {
        height: 1fr;
        margin-bottom: 1;
        border: solid #202736;
        padding: 0 1;
        background: #10141c;
    }

    #detail-synopsis {
        color: #cbd5e1;
    }

    #episode-label {
        color: #94a3b8;
        margin-bottom: 0;
    }

    #episode-select {
        margin-bottom: 1;
    }

    .hidden {
        display: none;
    }

    #action-bar {
        height: 3;
        align: left middle;
    }

    #btn-play {
        background: #10b981;
        color: #0b1117;
        text-style: bold;
        margin-right: 1;
        width: 1fr;
    }

    #btn-download {
        background: #2563eb;
        color: #f8fafc;
        margin-right: 1;
        min-width: 11;
    }

    #btn-watchlist {
        background: #334155;
        color: #f8fafc;
        min-width: 12;
    }

    #status-bar {
        height: 1;
        background: #161b24;
        color: #94a3b8;
        padding: 0 1;
    }
    """

    BINDINGS = [
        Binding("/", "focus_search", "Cari"),
        Binding("g", "focus_genre", "Genre"),
        Binding("p", "play_selected", "Putar"),
        Binding("d", "download_selected", "Unduh"),
        Binding("b", "toggle_watchlist", "Watchlist"),
        Binding("1", "cat_trending", "Trending", show=False),
        Binding("2", "cat_indonesia", "Film Indo", show=False),
        Binding("3", "cat_latest", "Terbaru", show=False),
        Binding("4", "cat_series", "Series", show=False),
        Binding("5", "cat_horror_id", "Horor", show=False),
        Binding("6", "cat_watchlist", "Watchlist", show=False),
        Binding("7", "cat_history", "Riwayat", show=False),
        Binding("r", "reload_current", "Refresh"),
        Binding("q", "quit", "Keluar"),
    ]

    def __init__(
        self,
        config: AppConfig,
        *,
        provider: BaseProvider | None = None,
        provider_name: str | None = None,
        mirror_override: str | None = None,
        use_playwright: bool | None = None,
        sync_mirrors: bool = False,
        verify_streams: bool | None = None,
        initial_query: str = "",
        initial_genre: str = "",
        initial_quality: str | None = None,
        debug: bool = False,
    ) -> None:
        super().__init__()
        self.config = config
        self.debug_logger = DebugLogger(enabled=debug)
        self.platform = detect_platform()
        self.history = HistoryStore(config.resolved_history_path)
        self.watchlist = WatchlistStore(config.resolved_watchlist_path)
        self.provider: BaseProvider = provider or create_provider(
            config,
            provider_name=provider_name,
            mirror_override=mirror_override,
            use_playwright=use_playwright,
            sync_mirrors=sync_mirrors,
            verify_streams=verify_streams,
            debug=debug,
        )
        self.initial_query = initial_query.strip()
        self.initial_genre = initial_genre.strip()
        self.selected_genre = self.initial_genre or "all"
        self.selected_quality = initial_quality or config.quality or "720p"
        self.active_category = "trending"
        self.current_items: list[MovieItem] = []
        self.selected_movie: MovieItem | None = None
        self.selected_details: MovieDetails | None = None
        self.current_episodes: list[EpisodeItem] = []
        self._busy_playback = False
        self._suppress_genre_event = False
        self.sub_title = f"{self.provider.name.upper()} • {platform_label(self.platform)}"

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="top-bar"):
            yield Input(
                value=self.initial_query,
                placeholder="Cari film / serial Indonesia & luar... (tekan /)",
                id="search-input",
            )
            yield Button("Cari", id="btn-search")
            init_g = next(
                (v for _, v in _GENRE_OPTIONS if v.lower() == self.selected_genre.lower()),
                "all",
            )
            yield Select(
                _GENRE_OPTIONS,
                value=init_g,
                allow_blank=False,
                id="genre-select",
            )
            init_q = (
                self.selected_quality
                if any(v == self.selected_quality for _, v in _QUALITY_OPTIONS)
                else "720p"
            )
            yield Select(
                _QUALITY_OPTIONS,
                value=init_q,
                allow_blank=False,
                id="quality-select",
            )

        with Horizontal(id="category-bar"):
            for key, label in _CATEGORIES:
                classes = "cat-btn active" if key == self.active_category else "cat-btn"
                yield Button(label, id=f"cat-{key}", classes=classes)

        with Horizontal(id="main-body"):
            with Vertical(id="list-pane"):
                yield Label("Memuat daftar film...", id="list-header")
                yield ListView(id="movie-list")

            with Vertical(id="detail-pane"):
                yield Static("Pilih film di sebelah kiri", id="detail-title")
                yield Static("", id="detail-meta")
                yield Static("", id="detail-resume", classes="hidden")
                with VerticalScroll(id="synopsis-scroll"):
                    yield Static(
                        "Gunakan ↑/↓ untuk memilih film, / untuk mencari, atau tekan 1-7 untuk ganti kategori.",
                        id="detail-synopsis",
                    )
                yield Label("Episode:", id="episode-label", classes="hidden")
                yield Select([], allow_blank=True, id="episode-select", classes="hidden")
                with Horizontal(id="action-bar"):
                    yield Button("▶ Putar", id="btn-play", disabled=True)
                    yield Button("⬇ Unduh", id="btn-download", disabled=True)
                    yield Button("★ Simpan", id="btn-watchlist", disabled=True)

        yield Static(
            f"Siap • Platform: {platform_label(self.platform)} • Provider: {self.provider.name}",
            id="status-bar",
        )
        yield Footer()

    def on_mount(self) -> None:
        if self.initial_query:
            self._run_search_worker(self.initial_query)
        elif self.initial_genre:
            self._load_genre_worker(self.initial_genre)
        else:
            self._load_category("trending")

    def _set_status(self, message: str) -> None:
        self.query_one("#status-bar", Static).update(message)

    def _set_active_category_button(self, active_key: str | None) -> None:
        for key, _ in _CATEGORIES:
            btn = self.query_one(f"#cat-{key}", Button)
            if key == active_key:
                btn.add_class("active")
            else:
                btn.remove_class("active")

    def _populate_movie_list(
        self,
        items: list[MovieItem],
        header_text: str,
        badges: dict[str, str] | None = None,
    ) -> None:
        self.current_items = items
        self.query_one("#list-header", Label).update(header_text)
        lv = self.query_one("#movie-list", ListView)
        lv.clear()
        badge_map = badges or {}
        for item in items:
            lv.append(MovieRow(item, extra_badge=badge_map.get(item.url, "")))
        if items:
            lv.index = 0
            lv.focus()
            self._select_movie(items[0])
        else:
            self.selected_movie = None
            self.selected_details = None
            self._render_empty_detail("Tidak ada film ditemukan.")

    def _render_empty_detail(self, msg: str) -> None:
        self.query_one("#detail-title", Static).update(msg)
        self.query_one("#detail-meta", Static).update("")
        self.query_one("#detail-resume", Static).add_class("hidden")
        self.query_one("#detail-synopsis", Static).update("")
        self.query_one("#episode-label", Label).add_class("hidden")
        self.query_one("#episode-select", Select).add_class("hidden")
        self.query_one("#btn-play", Button).disabled = True
        self.query_one("#btn-download", Button).disabled = True
        self.query_one("#btn-watchlist", Button).disabled = True

    def _select_movie(self, movie: MovieItem) -> None:
        self.selected_movie = movie
        self.selected_details = None
        self.current_episodes = []

        self.query_one("#detail-title", Static).update(movie.title)
        meta_bits = [b for b in [movie.provider.upper(), movie.year, movie.quality, f"★ {movie.rating}" if movie.rating else ""] if b]
        self.query_one("#detail-meta", Static).update("  •  ".join(meta_bits))

        hist = self.history.get(movie.url)
        resume_widget = self.query_one("#detail-resume", Static)
        if hist and hist.position_seconds >= 5:
            resume_widget.update(f"🕒 Lanjut dari {hist.progress_label()}")
            resume_widget.remove_class("hidden")
        else:
            resume_widget.add_class("hidden")

        self.query_one("#detail-synopsis", Static).update("Memuat detail & daftar episode...")
        self.query_one("#episode-label", Label).add_class("hidden")
        self.query_one("#episode-select", Select).add_class("hidden")

        self.query_one("#btn-play", Button).disabled = False
        self.query_one("#btn-download", Button).disabled = False
        wl_btn = self.query_one("#btn-watchlist", Button)
        wl_btn.disabled = False
        wl_btn.label = "★ Tersimpan" if self.watchlist.contains(movie.url) else "☆ Simpan"

        self._load_details_worker(movie)

    def _apply_details(self, movie_url: str, details: MovieDetails | None, err: str = "") -> None:
        if not self.selected_movie or self.selected_movie.url != movie_url:
            return
        if err or details is None:
            self.query_one("#detail-synopsis", Static).update(
                f"Detail tidak tersedia ({err or 'coba langsung tekan Putar'})."
            )
            return

        self.selected_details = details
        meta_bits = [
            b
            for b in [
                self.selected_movie.provider.upper(),
                details.year or self.selected_movie.year,
                self.selected_movie.quality,
                f"★ {details.rating or self.selected_movie.rating}"
                if (details.rating or self.selected_movie.rating)
                else "",
                ", ".join(details.genres[:3]) if details.genres else "",
            ]
            if b
        ]
        self.query_one("#detail-meta", Static).update("  •  ".join(meta_bits))
        self.query_one("#detail-synopsis", Static).update(
            details.synopsis or "Sinopsis belum tersedia. Tekan Putar (p / Enter) untuk menonton."
        )

        ep_label = self.query_one("#episode-label", Label)
        ep_select = self.query_one("#episode-select", Select)
        if details.episodes:
            self.current_episodes = details.episodes
            options = [
                (ep.display_label(), str(idx))
                for idx, ep in enumerate(details.episodes)
            ]
            ep_select.set_options(options)
            ep_select.value = "0"
            ep_label.update(f"Episode ({len(details.episodes)} tersedia):")
            ep_label.remove_class("hidden")
            ep_select.remove_class("hidden")
        else:
            self.current_episodes = []
            ep_label.add_class("hidden")
            ep_select.add_class("hidden")

    def _load_category(self, category: str) -> None:
        self.active_category = category
        self._set_active_category_button(category)
        if self.selected_genre != "all":
            self.selected_genre = "all"
            self._suppress_genre_event = True
            self.query_one("#genre-select", Select).value = "all"
            self._suppress_genre_event = False

        if category == "watchlist":
            entries = self.watchlist.list_entries()
            items = [e.to_movie_item() for e in entries]
            self._populate_movie_list(items, f"Watchlist ({len(items)} film)")
            self._set_status(f"Menampilkan {len(items)} film di Watchlist.")
            return

        if category == "history":
            entries = self.history.list_entries()
            items = [
                MovieItem(
                    title=e.title,
                    url=e.url,
                    year=e.year,
                    quality=e.quality,
                    provider=e.provider,
                )
                for e in entries
            ]
            badges = {e.url: e.progress_label() for e in entries}
            self._populate_movie_list(items, f"Riwayat Tontonan ({len(items)})", badges=badges)
            self._set_status(f"Menampilkan {len(items)} riwayat tontonan.")
            return

        self._load_catalog_worker(category)

    @work(thread=True, exclusive=True, group="listing")
    def _load_catalog_worker(self, category: str) -> None:
        self.call_from_thread(self._set_status, f"Memuat katalog '{category}'...")
        try:
            items = self.provider.get_catalog(category)
            label_map = dict(_CATEGORIES)
            title = label_map.get(category, category).split(":", 1)[-1]
            self.call_from_thread(
                self._populate_movie_list,
                items,
                f"{title} ({len(items)} film)",
            )
            self.call_from_thread(
                self._set_status,
                f"Katalog {title} dimuat ({len(items)} film) • {platform_label(self.platform)}",
            )
        except Exception as exc:
            self.call_from_thread(
                self._populate_movie_list, [], f"Gagal memuat {category}"
            )
            self.call_from_thread(self._set_status, f"Error katalog: {exc}")

    @work(thread=True, exclusive=True, group="listing")
    def _load_genre_worker(self, genre: str, country: str = "All") -> None:
        self.call_from_thread(self._set_active_category_button, None)
        label_extra = f" ({country})" if country != "All" else ""
        self.call_from_thread(
            self._set_status,
            f"Memuat film genre '{genre}'{label_extra}...",
        )
        try:
            items = self.provider.get_by_genre(genre, country=country)
            self.call_from_thread(
                self._populate_movie_list,
                items,
                f"Genre: {genre}{label_extra} ({len(items)} film)",
            )
            self.call_from_thread(
                self._set_status,
                f"Genre {genre}{label_extra} dimuat ({len(items)} film) • {platform_label(self.platform)}",
            )
        except Exception as exc:
            self.call_from_thread(
                self._populate_movie_list, [], f"Gagal memuat genre {genre}"
            )
            self.call_from_thread(self._set_status, f"Error genre: {exc}")

    @work(thread=True, exclusive=True, group="listing")
    def _run_search_worker(self, query: str) -> None:
        self.call_from_thread(self._set_active_category_button, None)
        self.call_from_thread(
            self._set_status,
            f"Mencari '{query}' secara paralel di provider aktif...",
        )
        try:
            items = self.provider.search(query)
            err_note = ""
            if isinstance(self.provider, AutoProvider) and self.provider.last_search_errors:
                err_note = f" ({len(self.provider.last_search_errors)} provider dilewati)"
            self.call_from_thread(
                self._populate_movie_list,
                items,
                f"Hasil '{query}' ({len(items)} ditemukan)",
            )
            self.call_from_thread(
                self._set_status,
                f"Selesai mencari '{query}': {len(items)} hasil{err_note}.",
            )
        except Exception as exc:
            self.call_from_thread(self._set_status, f"Pencarian gagal: {exc}")

    @work(thread=True, exclusive=True, group="details")
    def _load_details_worker(self, movie: MovieItem) -> None:
        try:
            if isinstance(self.provider, AutoProvider):
                details = self.provider.get_details(movie.url, provider_name=movie.provider)
            else:
                details = self.provider.get_details(movie.url)
            self.call_from_thread(self._apply_details, movie.url, details, "")
        except Exception as exc:
            self.call_from_thread(self._apply_details, movie.url, None, str(exc))

    def _pick_stream_for_quality(self, streams: list[StreamSource]) -> StreamSource:
        from main import pick_best_stream

        chosen = pick_best_stream(
            streams,
            self.selected_quality,
            interactive=False,
            fzf_path=self.config.fzf_path,
            use_fzf=False,
        )
        return chosen or streams[0]

    @work(thread=True, exclusive=True, group="playback")
    def _playback_worker(self, movie: MovieItem, download: bool) -> None:
        if self._busy_playback:
            return
        self._busy_playback = True
        try:
            target_movie = movie
            display_title = movie.title

            # Cek apakah user memilih episode serial
            if self.current_episodes:
                ep_select = self.query_one("#episode-select", Select)
                if ep_select.value not in (None, Select.BLANK):
                    ep_idx = int(str(ep_select.value))
                    if 0 <= ep_idx < len(self.current_episodes):
                        ep = self.current_episodes[ep_idx]
                        display_title = f"{movie.title} - {ep.display_label()}"
                        target_movie = MovieItem(
                            title=display_title,
                            url=ep.url,
                            year=movie.year,
                            quality=movie.quality,
                            rating=movie.rating,
                            provider=movie.provider,
                        )

            self.call_from_thread(
                self._set_status,
                f"Mengekstrak stream untuk '{display_title}'...",
            )

            if isinstance(self.provider, AutoProvider):
                streams, winner, win_url = self.provider.get_streams_with_failover(
                    target_movie,
                    on_status=lambda msg: self.call_from_thread(self._set_status, msg),
                )
            else:
                streams = self.provider.get_streams(target_movie.url)
                winner = self.provider.name
                win_url = target_movie.url

            # Fallback ke stream tersimpan di riwayat bila ekstraksi gagal
            if not streams:
                prev = self.history.get(target_movie.url)
                if prev and prev.stream_url:
                    subs = [SubtitleTrack(url=prev.subtitle_url)] if prev.subtitle_url else []
                    streams = [
                        StreamSource(
                            url=prev.stream_url,
                            quality=prev.quality or "auto",
                            server_name=prev.server_name,
                            stream_type="mp4" if ".mp4" in prev.stream_url.lower() else "hls",
                            referer=prev.referer,
                            user_agent=prev.user_agent or self.config.user_agent,
                            headers=dict(prev.headers),
                            subtitles=subs,
                        )
                    ]

            if not streams:
                self.call_from_thread(
                    self._set_status,
                    f"Gagal: tidak ditemukan stream aktif untuk '{display_title}'.",
                )
                return

            stream = self._pick_stream_for_quality(streams)
            prev_entry = self.history.get(win_url)
            start_pos = prev_entry.position_seconds if (prev_entry and not download) else 0.0
            media_title = f"{display_title} ({movie.year})" if movie.year else display_title

            self.call_from_thread(
                self._launch_external_player,
                stream,
                display_title,
                media_title,
                win_url,
                movie.year,
                winner,
                start_pos,
                download,
            )
        except Exception as exc:
            self.call_from_thread(self._set_status, f"Error ekstraksi: {exc}")
        finally:
            self._busy_playback = False

    def _launch_external_player(
        self,
        stream: StreamSource,
        display_title: str,
        media_title: str,
        win_url: str,
        year: str,
        winner: str,
        start_pos: float,
        download: bool,
    ) -> None:
        try:
            with self.suspend():
                if download:
                    rc = download_stream(
                        stream,
                        self.config,
                        title=media_title,
                        debug=self.debug_logger,
                    )
                    input("\nUnduhan selesai (tekan Enter untuk kembali ke TUI)...")
                    self._set_status(
                        f"Unduhan '{display_title}' selesai (exit={rc})."
                    )
                    return

                res = play_stream(
                    stream,
                    self.config,
                    title=media_title,
                    start_seconds=start_pos,
                    debug=self.debug_logger,
                )

            self.history.record(
                HistoryEntry(
                    title=display_title,
                    url=win_url,
                    provider=winner,
                    year=year,
                    quality=stream.quality,
                    server_name=stream.server_name,
                    stream_url=stream.url,
                    referer=stream.referer,
                    user_agent=stream.user_agent or self.config.user_agent,
                    headers=dict(stream.headers),
                    subtitle_url=stream.subtitles[0].url if stream.subtitles else "",
                    position_seconds=res.position_seconds,
                    duration_seconds=res.duration_seconds,
                )
            )
            pos_note = (
                f" • tersimpan di {format_timestamp(res.position_seconds)}"
                if res.position_seconds >= 5
                else ""
            )
            self._set_status(
                f"Selesai memutar [{winner}] {display_title} [{stream.quality}] via {res.backend}{pos_note}"
            )
            if self.selected_movie and self.selected_movie.url == win_url:
                self._select_movie(self.selected_movie)
        except Exception as exc:
            self._set_status(f"Gagal memutar: {exc}")

    # ------------------------------------------------------------------
    # Event Handlers & Key Actions
    # ------------------------------------------------------------------
    @on(Input.Submitted, "#search-input")
    def _on_search_submitted(self, event: Input.Submitted) -> None:
        q = event.value.strip()
        if q:
            self._run_search_worker(q)

    @on(Select.Changed, "#genre-select")
    def _on_genre_changed(self, event: Select.Changed) -> None:
        if self._suppress_genre_event or event.value in (None, Select.BLANK):
            return
        val = str(event.value)
        self.selected_genre = val
        if val == "all":
            self._load_category(self.active_category or "trending")
        else:
            country = "Indonesia" if self.active_category == "indonesia" else "All"
            self._load_genre_worker(val, country=country)

    @on(Select.Changed, "#quality-select")
    def _on_quality_changed(self, event: Select.Changed) -> None:
        if event.value not in (None, Select.BLANK):
            self.selected_quality = str(event.value)
            self._set_status(f"Preferensi kualitas diubah ke {self.selected_quality}.")

    @on(ListView.Highlighted, "#movie-list")
    def _on_movie_highlighted(self, event: ListView.Highlighted) -> None:
        if isinstance(event.item, MovieRow):
            self._select_movie(event.item.movie)

    @on(ListView.Selected, "#movie-list")
    def _on_movie_selected(self, event: ListView.Selected) -> None:
        if isinstance(event.item, MovieRow):
            self.selected_movie = event.item.movie
            self.action_play_selected()

    @on(Button.Pressed)
    def _on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "btn-search":
            q = self.query_one("#search-input", Input).value.strip()
            if q:
                self._run_search_worker(q)
        elif bid == "btn-play":
            self.action_play_selected()
        elif bid == "btn-download":
            self.action_download_selected()
        elif bid == "btn-watchlist":
            self.action_toggle_watchlist()
        elif bid.startswith("cat-"):
            self._load_category(bid.removeprefix("cat-"))

    def action_focus_search(self) -> None:
        inp = self.query_one("#search-input", Input)
        inp.focus()

    def action_focus_genre(self) -> None:
        sel = self.query_one("#genre-select", Select)
        sel.focus()
        sel.action_show_overlay()

    def action_play_selected(self) -> None:
        if self.selected_movie:
            self._playback_worker(self.selected_movie, download=False)

    def action_download_selected(self) -> None:
        if self.selected_movie:
            self._playback_worker(self.selected_movie, download=True)

    def action_toggle_watchlist(self) -> None:
        if not self.selected_movie:
            return
        added = self.watchlist.toggle(self.selected_movie)
        btn = self.query_one("#btn-watchlist", Button)
        btn.label = "★ Tersimpan" if added else "☆ Simpan"
        self._set_status(
            f"'{self.selected_movie.title}' "
            + ("ditambahkan ke Watchlist." if added else "dihapus dari Watchlist.")
        )
        if self.active_category == "watchlist":
            self._load_category("watchlist")

    def action_reload_current(self) -> None:
        q = self.query_one("#search-input", Input).value.strip()
        if self.selected_genre != "all":
            country = "Indonesia" if self.active_category == "indonesia" else "All"
            self._load_genre_worker(self.selected_genre, country=country)
        elif q and self.active_category is None:
            self._run_search_worker(q)
        else:
            self._load_category(self.active_category or "trending")

    def action_cat_trending(self) -> None:
        self._load_category("trending")

    def action_cat_indonesia(self) -> None:
        self._load_category("indonesia")

    def action_cat_latest(self) -> None:
        self._load_category("latest")

    def action_cat_series(self) -> None:
        self._load_category("series")

    def action_cat_horror_id(self) -> None:
        self._load_category("horror_id")

    def action_cat_watchlist(self) -> None:
        self._load_category("watchlist")

    def action_cat_history(self) -> None:
        self._load_category("history")


def run_tui(
    config: AppConfig,
    *,
    provider_name: str | None = None,
    mirror_override: str | None = None,
    use_playwright: bool | None = None,
    sync_mirrors: bool = False,
    verify_streams: bool | None = None,
    initial_query: str = "",
    initial_genre: str = "",
    initial_quality: str | None = None,
    debug: bool = False,
) -> int:
    app = FilmTuiApp(
        config,
        provider_name=provider_name,
        mirror_override=mirror_override,
        use_playwright=use_playwright,
        sync_mirrors=sync_mirrors,
        verify_streams=verify_streams,
        initial_query=initial_query,
        initial_genre=initial_genre,
        initial_quality=initial_quality,
        debug=debug,
    )
    app.run()
    return 0
