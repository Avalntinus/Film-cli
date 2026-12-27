"""Antarmuka TUI layar penuh berbasis Textual untuk film-cli (Linux, Windows, macOS, Termux)."""

from __future__ import annotations

from dataclasses import replace

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Footer, Header, Input, Label, ListItem, ListView, Select, Static

from config_loader import AppConfig
from history import HistoryEntry, HistoryStore, format_timestamp
from platform_utils import detect_platform, platform_label
from player import download_stream, play_stream
from poster import PosterRenderer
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
        min-width: 9;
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
        width: 54%;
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

    #pagination-bar {
        height: 3;
        background: #181d27;
        padding: 0 1;
        align: center middle;
        border-top: solid #242c3d;
    }

    .page-btn {
        min-width: 11;
        background: #1e2636;
        color: #e2e8f0;
        border: none;
    }

    #page-label {
        width: 1fr;
        text-align: center;
        color: #94a3b8;
        padding-top: 1;
    }

    ListItem {
        padding: 0 1;
    }

    ListItem.--highlight {
        background: #243047;
    }

    #detail-pane {
        width: 46%;
        height: 1fr;
        border: round #2b3446;
        background: #141821;
        padding: 1 2;
    }

    #detail-header {
        height: auto;
        margin-bottom: 1;
    }

    #poster-box {
        width: 22;
        height: 11;
        margin-right: 2;
        background: #0b0e14;
        border: solid #242c3d;
        content-align: center middle;
    }

    #detail-head-meta {
        width: 1fr;
        height: auto;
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
        min-height: 4;
        margin-bottom: 1;
        border: solid #202736;
        padding: 0 1;
        background: #10141c;
    }

    #detail-synopsis {
        color: #cbd5e1;
    }

    .picker-label {
        color: #94a3b8;
        height: 1;
    }

    #episode-select, #stream-select, #subtitle-select {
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

    #btn-streams {
        background: #475569;
        color: #f8fafc;
        margin-right: 1;
        min-width: 13;
    }

    #btn-download {
        background: #2563eb;
        color: #f8fafc;
        margin-right: 1;
        min-width: 10;
    }

    #btn-watchlist {
        background: #334155;
        color: #f8fafc;
        min-width: 11;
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
        Binding("s", "load_streams", "Server/Sub"),
        Binding("p", "play_selected", "Putar"),
        Binding("d", "download_selected", "Unduh"),
        Binding("b", "toggle_watchlist", "Watchlist"),
        Binding("[", "prev_page", "Prev"),
        Binding("]", "next_page", "Next"),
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
        initial_page: int = 1,
        enable_poster: bool = True,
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
        self.enable_poster = enable_poster
        self.poster_renderer = PosterRenderer(self.provider.http, debug=self.debug_logger)

        self.initial_query = initial_query.strip()
        self.initial_genre = initial_genre.strip()
        self.selected_genre = self.initial_genre or "all"
        self.selected_quality = initial_quality or config.quality or "720p"
        self.active_category = "trending"
        self.view_mode = "catalog"  # catalog | genre | search | watchlist | history
        self.current_query = self.initial_query
        self.current_page = max(1, initial_page)

        self.current_items: list[MovieItem] = []
        self.selected_movie: MovieItem | None = None
        self.selected_details: MovieDetails | None = None
        self.current_episodes: list[EpisodeItem] = []

        # Stream & subtitle yang sudah dimuat secara interaktif (via tombol 's')
        self.loaded_streams: list[StreamSource] = []
        self.loaded_streams_key: str = ""
        self.loaded_winner_provider: str = ""
        self.loaded_winner_url: str = ""

        self._busy_playback = False
        self._suppress_genre_event = False
        self._suppress_stream_event = False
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
                with Horizontal(id="pagination-bar"):
                    yield Button("◀ Prev", id="btn-prev-page", classes="page-btn", disabled=True)
                    yield Static(f"Hal. {self.current_page}", id="page-label")
                    yield Button("Next ▶", id="btn-next-page", classes="page-btn")

            with Vertical(id="detail-pane"):
                with Horizontal(id="detail-header"):
                    yield Static("", id="poster-box", classes="hidden")
                    with Vertical(id="detail-head-meta"):
                        yield Static("Pilih film di sebelah kiri", id="detail-title")
                        yield Static("", id="detail-meta")
                        yield Static("", id="detail-resume", classes="hidden")
                with VerticalScroll(id="synopsis-scroll"):
                    yield Static(
                        "Gunakan ↑/↓ untuk memilih film, / untuk mencari, g untuk genre, "
                        "s untuk pilih server/subtitle, atau [ / ] untuk ganti halaman.",
                        id="detail-synopsis",
                    )
                yield Label("Episode:", id="episode-label", classes="picker-label hidden")
                yield Select([], allow_blank=True, id="episode-select", classes="hidden")
                yield Label("Server / Resolusi:", id="stream-label", classes="picker-label hidden")
                yield Select([], allow_blank=True, id="stream-select", classes="hidden")
                yield Label("Subtitle:", id="subtitle-label", classes="picker-label hidden")
                yield Select([], allow_blank=True, id="subtitle-select", classes="hidden")
                with Horizontal(id="action-bar"):
                    yield Button("▶ Putar", id="btn-play", disabled=True)
                    yield Button("⚙ Server/Sub", id="btn-streams", disabled=True)
                    yield Button("⬇ Unduh", id="btn-download", disabled=True)
                    yield Button("☆ Simpan", id="btn-watchlist", disabled=True)

        yield Static(
            f"Siap • Platform: {platform_label(self.platform)} • Provider: {self.provider.name}",
            id="status-bar",
        )
        yield Footer()

    def on_mount(self) -> None:
        if self.initial_query:
            self._run_search_worker(self.initial_query, page=self.current_page)
        elif self.initial_genre:
            self._load_genre_worker(self.initial_genre, page=self.current_page)
        else:
            self._load_category("trending", page=self.current_page)

    def _set_status(self, message: str) -> None:
        self.query_one("#status-bar", Static).update(message)

    def _update_pagination_ui(self) -> None:
        pag_bar = self.query_one("#pagination-bar", Horizontal)
        if self.view_mode in ("watchlist", "history"):
            pag_bar.add_class("hidden")
            return
        pag_bar.remove_class("hidden")
        self.query_one("#page-label", Static).update(f"Hal. {self.current_page}")
        self.query_one("#btn-prev-page", Button).disabled = self.current_page <= 1
        self.query_one("#btn-next-page", Button).disabled = len(self.current_items) == 0

    def _set_active_category_button(self, active_key: str | None) -> None:
        for key, _ in _CATEGORIES:
            btn = self.query_one(f"#cat-{key}", Button)
            if key == active_key:
                btn.add_class("active")
            else:
                btn.remove_class("active")

    def _clear_stream_pickers(self) -> None:
        self.loaded_streams = []
        self.loaded_streams_key = ""
        self.loaded_winner_provider = ""
        self.loaded_winner_url = ""
        self.query_one("#stream-label", Label).add_class("hidden")
        self.query_one("#stream-select", Select).add_class("hidden")
        self.query_one("#subtitle-label", Label).add_class("hidden")
        self.query_one("#subtitle-select", Select).add_class("hidden")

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
        self._update_pagination_ui()
        if items:
            lv.index = 0
            lv.focus()
            self._select_movie(items[0])
        else:
            self.selected_movie = None
            self.selected_details = None
            self._render_empty_detail("Tidak ada film ditemukan.")

    def _render_empty_detail(self, msg: str) -> None:
        self._clear_stream_pickers()
        self.query_one("#poster-box", Static).add_class("hidden")
        self.query_one("#detail-title", Static).update(msg)
        self.query_one("#detail-meta", Static).update("")
        self.query_one("#detail-resume", Static).add_class("hidden")
        self.query_one("#detail-synopsis", Static).update("")
        self.query_one("#episode-label", Label).add_class("hidden")
        self.query_one("#episode-select", Select).add_class("hidden")
        self.query_one("#btn-play", Button).disabled = True
        self.query_one("#btn-streams", Button).disabled = True
        self.query_one("#btn-download", Button).disabled = True
        self.query_one("#btn-watchlist", Button).disabled = True

    def _select_movie(self, movie: MovieItem) -> None:
        self.selected_movie = movie
        self.selected_details = None
        self.current_episodes = []
        self._clear_stream_pickers()

        self.query_one("#detail-title", Static).update(movie.title)
        meta_bits = [
            b
            for b in [
                movie.provider.upper(),
                movie.year,
                movie.quality,
                f"★ {movie.rating}" if movie.rating else "",
            ]
            if b
        ]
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
        self.query_one("#btn-streams", Button).disabled = False
        self.query_one("#btn-download", Button).disabled = False
        wl_btn = self.query_one("#btn-watchlist", Button)
        wl_btn.disabled = False
        wl_btn.label = "★ Tersimpan" if self.watchlist.contains(movie.url) else "☆ Simpan"

        poster_box = self.query_one("#poster-box", Static)
        if self.enable_poster and movie.poster:
            poster_box.update("[dim]Poster...[/]")
            poster_box.remove_class("hidden")
            self._load_poster_worker(movie.url, movie.poster)
        else:
            poster_box.add_class("hidden")

        self._load_details_worker(movie)

    def _apply_poster(self, movie_url: str, ansi_art: str) -> None:
        if not self.selected_movie or self.selected_movie.url != movie_url:
            return
        poster_box = self.query_one("#poster-box", Static)
        if ansi_art:
            poster_box.update(Text.from_ansi(ansi_art))
            poster_box.remove_class("hidden")
        else:
            poster_box.add_class("hidden")

    def _apply_details(self, movie_url: str, details: MovieDetails | None, err: str = "") -> None:
        if not self.selected_movie or self.selected_movie.url != movie_url:
            return
        if err or details is None:
            self.query_one("#detail-synopsis", Static).update(
                f"Detail tidak tersedia ({err or 'coba langsung tekan Putar'})."
            )
            return

        self.selected_details = details
        if self.enable_poster and not self.selected_movie.poster and details.poster:
            self._load_poster_worker(movie_url, details.poster)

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
            details.synopsis
            or "Sinopsis belum tersedia. Tekan Putar (p) atau Server/Sub (s) untuk memilih resolusi & subtitle."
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

    def _current_target_movie(self) -> tuple[MovieItem | None, str]:
        if not self.selected_movie:
            return None, ""
        movie = self.selected_movie
        display_title = movie.title
        target_movie = movie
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
                        poster=movie.poster,
                        provider=movie.provider,
                    )
        return target_movie, display_title

    def _populate_subtitle_picker(self, stream: StreamSource) -> None:
        sub_label = self.query_one("#subtitle-label", Label)
        sub_select = self.query_one("#subtitle-select", Select)
        options: list[tuple[str, str]] = []
        for idx, sub in enumerate(stream.subtitles):
            lang_tag = f" [{sub.language}]" if sub.language else ""
            options.append((f"{sub.label}{lang_tag}", str(idx)))
        options.append(("Tanpa Subtitle", "none"))
        sub_select.set_options(options)
        sub_select.value = "0" if stream.subtitles else "none"
        sub_label.update(f"Subtitle ({len(stream.subtitles)} tersedia):")
        sub_label.remove_class("hidden")
        sub_select.remove_class("hidden")

    def _apply_loaded_streams(
        self,
        target_url: str,
        streams: list[StreamSource],
        winner: str,
        win_url: str,
    ) -> None:
        cur_target, _ = self._current_target_movie()
        if not cur_target or cur_target.url != target_url:
            return

        if not streams:
            self._clear_stream_pickers()
            self._set_status("Tidak ditemukan stream aktif untuk film/episode ini.")
            return

        # Urutkan sesuai preferensi kualitas aktif
        from main import pick_best_stream

        best = pick_best_stream(
            streams,
            self.selected_quality,
            interactive=False,
            fzf_path=self.config.fzf_path,
            use_fzf=False,
        )
        ordered = [best] + [s for s in streams if s is not best] if best else list(streams)

        self.loaded_streams = ordered
        self.loaded_streams_key = target_url
        self.loaded_winner_provider = winner
        self.loaded_winner_url = win_url

        stream_label = self.query_one("#stream-label", Label)
        stream_select = self.query_one("#stream-select", Select)
        self._suppress_stream_event = True
        stream_select.set_options(
            [(st.display_label(), str(idx)) for idx, st in enumerate(ordered)]
        )
        stream_select.value = "0"
        self._suppress_stream_event = False
        stream_label.update(f"Server / Resolusi [{winner}] ({len(ordered)} aktif):")
        stream_label.remove_class("hidden")
        stream_select.remove_class("hidden")

        self._populate_subtitle_picker(ordered[0])
        self._set_status(
            f"Siap diputar: {len(ordered)} stream aktif dari [{winner}] • pilih lalu tekan p/Enter."
        )

    def _selected_stream_with_chosen_sub(self) -> StreamSource | None:
        if not self.loaded_streams:
            return None
        st_select = self.query_one("#stream-select", Select)
        st_idx = 0
        if st_select.value not in (None, Select.BLANK):
            st_idx = int(str(st_select.value))
        if not (0 <= st_idx < len(self.loaded_streams)):
            st_idx = 0
        base_stream = self.loaded_streams[st_idx]

        sub_select = self.query_one("#subtitle-select", Select)
        val = str(sub_select.value) if sub_select.value not in (None, Select.BLANK) else "0"
        if val == "none":
            return replace(base_stream, subtitles=[])
        if val.isdigit():
            sub_idx = int(val)
            if 0 <= sub_idx < len(base_stream.subtitles):
                chosen = base_stream.subtitles[sub_idx]
                others = [s for i, s in enumerate(base_stream.subtitles) if i != sub_idx]
                return replace(base_stream, subtitles=[chosen] + others)
        return base_stream

    def _load_category(self, category: str, *, page: int = 1) -> None:
        self.active_category = category
        self.current_page = max(1, page)
        self._set_active_category_button(category)
        if self.selected_genre != "all":
            self.selected_genre = "all"
            self._suppress_genre_event = True
            self.query_one("#genre-select", Select).value = "all"
            self._suppress_genre_event = False

        if category == "watchlist":
            self.view_mode = "watchlist"
            entries = self.watchlist.list_entries()
            items = [e.to_movie_item() for e in entries]
            self._populate_movie_list(items, f"Watchlist ({len(items)} film)")
            self._set_status(f"Menampilkan {len(items)} film di Watchlist.")
            return

        if category == "history":
            self.view_mode = "history"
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

        self.view_mode = "catalog"
        self._load_catalog_worker(category, page=self.current_page)

    @work(thread=True, exclusive=True, group="listing")
    def _load_catalog_worker(self, category: str, page: int = 1) -> None:
        self.call_from_thread(self._set_status, f"Memuat katalog '{category}' (Hal. {page})...")
        try:
            items = self.provider.get_catalog(category, page=page)
            label_map = dict(_CATEGORIES)
            title = label_map.get(category, category).split(":", 1)[-1]
            self.call_from_thread(
                self._populate_movie_list,
                items,
                f"{title} — Hal. {page} ({len(items)} film)",
            )
            self.call_from_thread(
                self._set_status,
                f"Katalog {title} Hal. {page} dimuat ({len(items)} film) • {platform_label(self.platform)}",
            )
        except Exception as exc:
            self.call_from_thread(
                self._populate_movie_list, [], f"Gagal memuat {category}"
            )
            self.call_from_thread(self._set_status, f"Error katalog: {exc}")

    @work(thread=True, exclusive=True, group="listing")
    def _load_genre_worker(self, genre: str, country: str = "All", page: int = 1) -> None:
        self.view_mode = "genre"
        self.current_page = max(1, page)
        self.call_from_thread(self._set_active_category_button, None)
        label_extra = f" ({country})" if country != "All" else ""
        self.call_from_thread(
            self._set_status,
            f"Memuat film genre '{genre}'{label_extra} (Hal. {page})...",
        )
        try:
            items = self.provider.get_by_genre(genre, country=country, page=page)
            self.call_from_thread(
                self._populate_movie_list,
                items,
                f"Genre: {genre}{label_extra} — Hal. {page} ({len(items)} film)",
            )
            self.call_from_thread(
                self._set_status,
                f"Genre {genre}{label_extra} Hal. {page} dimuat ({len(items)} film)",
            )
        except Exception as exc:
            self.call_from_thread(
                self._populate_movie_list, [], f"Gagal memuat genre {genre}"
            )
            self.call_from_thread(self._set_status, f"Error genre: {exc}")

    @work(thread=True, exclusive=True, group="listing")
    def _run_search_worker(self, query: str, page: int = 1) -> None:
        self.view_mode = "search"
        self.current_query = query
        self.current_page = max(1, page)
        self.call_from_thread(self._set_active_category_button, None)
        self.call_from_thread(
            self._set_status,
            f"Mencari '{query}' (Hal. {page}) secara paralel di provider aktif...",
        )
        try:
            try:
                items = self.provider.search(query, page=page)  # type: ignore[call-arg]
            except TypeError:
                items = self.provider.search(query)
            err_note = ""
            if isinstance(self.provider, AutoProvider) and self.provider.last_search_errors:
                err_note = f" ({len(self.provider.last_search_errors)} provider dilewati)"
            self.call_from_thread(
                self._populate_movie_list,
                items,
                f"Hasil '{query}' — Hal. {page} ({len(items)} ditemukan)",
            )
            self.call_from_thread(
                self._set_status,
                f"Selesai mencari '{query}' Hal. {page}: {len(items)} hasil{err_note}.",
            )
        except Exception as exc:
            self.call_from_thread(self._set_status, f"Pencarian gagal: {exc}")

    @work(thread=True, exclusive=True, group="poster")
    def _load_poster_worker(self, movie_url: str, poster_url: str) -> None:
        ansi = self.poster_renderer.render_url(poster_url, width=20, height=9)
        self.call_from_thread(self._apply_poster, movie_url, ansi)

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

    @work(thread=True, exclusive=True, group="streams")
    def _fetch_streams_worker(self, target_movie: MovieItem, display_title: str) -> None:
        self.call_from_thread(
            self._set_status,
            f"Memuat daftar server & subtitle untuk '{display_title}'...",
        )
        try:
            if isinstance(self.provider, AutoProvider):
                streams, winner, win_url = self.provider.get_streams_with_failover(
                    target_movie,
                    on_status=lambda msg: self.call_from_thread(self._set_status, msg),
                )
            else:
                streams = self.provider.get_streams(target_movie.url)
                winner = self.provider.name
                win_url = target_movie.url
            self.call_from_thread(
                self._apply_loaded_streams, target_movie.url, streams, winner, win_url
            )
        except Exception as exc:
            self.call_from_thread(self._set_status, f"Gagal memuat server/sub: {exc}")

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
    def _playback_worker(self, download: bool) -> None:
        if self._busy_playback:
            return
        target_movie, display_title = self._current_target_movie()
        if not target_movie:
            return
        self._busy_playback = True
        try:
            stream: StreamSource | None = None
            winner = target_movie.provider or self.provider.name
            win_url = target_movie.url

            # Pakai pilihan server & subtitle dari picker jika sudah dimuat untuk film/episode ini
            if self.loaded_streams and self.loaded_streams_key == target_movie.url:
                stream = self._selected_stream_with_chosen_sub()
                winner = self.loaded_winner_provider or winner
                win_url = self.loaded_winner_url or win_url
            else:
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

                if streams:
                    stream = self._pick_stream_for_quality(streams)

            if stream is None:
                self.call_from_thread(
                    self._set_status,
                    f"Gagal: tidak ditemukan stream aktif untuk '{display_title}'.",
                )
                return

            prev_entry = self.history.get(win_url)
            start_pos = prev_entry.position_seconds if (prev_entry and not download) else 0.0
            media_title = (
                f"{display_title} ({target_movie.year})"
                if target_movie.year
                else display_title
            )

            self.call_from_thread(
                self._launch_external_player,
                stream,
                display_title,
                media_title,
                win_url,
                target_movie.year,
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
            self._run_search_worker(q, page=1)

    @on(Select.Changed, "#genre-select")
    def _on_genre_changed(self, event: Select.Changed) -> None:
        if self._suppress_genre_event or event.value in (None, Select.BLANK):
            return
        val = str(event.value)
        self.selected_genre = val
        if val == "all":
            self._load_category(self.active_category or "trending", page=1)
        else:
            country = "Indonesia" if self.active_category == "indonesia" else "All"
            self._load_genre_worker(val, country=country, page=1)

    @on(Select.Changed, "#quality-select")
    def _on_quality_changed(self, event: Select.Changed) -> None:
        if event.value not in (None, Select.BLANK):
            self.selected_quality = str(event.value)
            self._set_status(f"Preferensi kualitas diubah ke {self.selected_quality}.")

    @on(Select.Changed, "#episode-select")
    def _on_episode_changed(self, event: Select.Changed) -> None:
        # Reset daftar stream jika episode diganti agar tidak memakai stream episode lama
        self._clear_stream_pickers()

    @on(Select.Changed, "#stream-select")
    def _on_stream_changed(self, event: Select.Changed) -> None:
        if self._suppress_stream_event or event.value in (None, Select.BLANK):
            return
        idx = int(str(event.value))
        if 0 <= idx < len(self.loaded_streams):
            self._populate_subtitle_picker(self.loaded_streams[idx])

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
                self._run_search_worker(q, page=1)
        elif bid == "btn-play":
            self.action_play_selected()
        elif bid == "btn-streams":
            self.action_load_streams()
        elif bid == "btn-download":
            self.action_download_selected()
        elif bid == "btn-watchlist":
            self.action_toggle_watchlist()
        elif bid == "btn-prev-page":
            self.action_prev_page()
        elif bid == "btn-next-page":
            self.action_next_page()
        elif bid.startswith("cat-"):
            self._load_category(bid.removeprefix("cat-"), page=1)

    def _go_to_page(self, new_page: int) -> None:
        if self.view_mode in ("watchlist", "history"):
            return
        target = max(1, new_page)
        if target == self.current_page:
            return
        self.current_page = target
        if self.view_mode == "genre" and self.selected_genre != "all":
            country = "Indonesia" if self.active_category == "indonesia" else "All"
            self._load_genre_worker(self.selected_genre, country=country, page=target)
        elif self.view_mode == "search" and self.current_query:
            self._run_search_worker(self.current_query, page=target)
        else:
            self._load_catalog_worker(self.active_category or "trending", page=target)

    def action_prev_page(self) -> None:
        if self.current_page > 1:
            self._go_to_page(self.current_page - 1)

    def action_next_page(self) -> None:
        if self.current_items:
            self._go_to_page(self.current_page + 1)

    def action_focus_search(self) -> None:
        self.query_one("#search-input", Input).focus()

    def action_focus_genre(self) -> None:
        sel = self.query_one("#genre-select", Select)
        sel.focus()
        sel.action_show_overlay()

    def action_load_streams(self) -> None:
        target_movie, display_title = self._current_target_movie()
        if target_movie:
            self._fetch_streams_worker(target_movie, display_title)

    def action_play_selected(self) -> None:
        if self.selected_movie:
            self._playback_worker(download=False)

    def action_download_selected(self) -> None:
        if self.selected_movie:
            self._playback_worker(download=True)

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
        if self.view_mode == "genre" and self.selected_genre != "all":
            country = "Indonesia" if self.active_category == "indonesia" else "All"
            self._load_genre_worker(
                self.selected_genre, country=country, page=self.current_page
            )
        elif self.view_mode == "search" and self.current_query:
            self._run_search_worker(self.current_query, page=self.current_page)
        else:
            self._load_category(self.active_category or "trending", page=self.current_page)

    def action_cat_trending(self) -> None:
        self._load_category("trending", page=1)

    def action_cat_indonesia(self) -> None:
        self._load_category("indonesia", page=1)

    def action_cat_latest(self) -> None:
        self._load_category("latest", page=1)

    def action_cat_series(self) -> None:
        self._load_category("series", page=1)

    def action_cat_horror_id(self) -> None:
        self._load_category("horror_id", page=1)

    def action_cat_watchlist(self) -> None:
        self._load_category("watchlist", page=1)

    def action_cat_history(self) -> None:
        self._load_category("history", page=1)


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
    initial_page: int = 1,
    enable_poster: bool = True,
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
        initial_page=initial_page,
        enable_poster=enable_poster,
        debug=debug,
    )
    app.run()
    return 0
