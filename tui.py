"""Antarmuka TUI layar penuh berbasis Textual untuk film-cli (Linux, Windows, macOS, Termux)."""

from __future__ import annotations

from dataclasses import replace

from rich.markup import escape as escape_markup
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Center, Horizontal, Vertical, VerticalScroll
from textual.timer import Timer
from textual.widgets import (
    Button,
    Footer,
    Header,
    Input,
    Label,
    ListItem,
    ListView,
    LoadingIndicator,
    Select,
    Static,
)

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
    ("trending", "Trending"),
    ("indonesia", "Film Indo"),
    ("latest", "Terbaru"),
    ("series", "Series"),
    ("horror_id", "Horor"),
    ("watchlist", "Watchlist"),
    ("history", "Riwayat"),
)

_CATEGORY_KEYS: tuple[str, ...] = tuple(k for k, _ in _CATEGORIES)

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

_SPINNER_FRAMES: tuple[str, ...] = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")

_PLAYABILITY_ICONS: dict[str, str] = {
    "verified": "[bold #10b981]✔[/]",
    "high": "[bold #10b981]●[/]",
    "medium": "[bold #f59e0b]◐[/]",
    "low": "[bold #ef4444]✖[/]",
    "unknown": "[dim]○[/]",
}

_EMPTY_ART: dict[str, str] = {
    "search": (
        "    ╭──────────╮\n"
        "    │   (  )   │   Tidak ada film yang cocok.\n"
        "    │    \\/    │   Coba kata kunci lain atau ganti tab.\n"
        "    ╰──────────╯"
    ),
    "warning": (
        "       /\\ \n"
        "      /!!\\   Gagal memuat daftar film.\n"
        "     /____\\  Tekan 'r' untuk coba lagi atau ←/→ ganti tab."
    ),
    "empty": (
        "   ┌────────────┐\n"
        "   │  ▪  ▪  ▪   │  Daftar masih kosong.\n"
        "   │  ▶  FILM   │  Simpan film dengan 'b' atau tonton film dulu.\n"
        "   └────────────┘"
    ),
}


def format_playability_badge(level: str, note: str = "") -> tuple[str, str]:
    """Mengembalikan (css_class, teks_label) untuk indikator peluang pemutaran film."""
    lvl = (level or "unknown").lower()
    if lvl == "verified":
        prefix = "✔ TERVERIFIKASI BISA DIPUTAR"
        css = "play-high"
    elif lvl == "high":
        prefix = "● PELUANG TINGGI"
        css = "play-high"
    elif lvl == "medium":
        prefix = "◐ PELUANG SEDANG"
        css = "play-medium"
    elif lvl == "low":
        prefix = "✖ KEMUNGKINAN TIDAK BISA DIPUTAR"
        css = "play-low"
    else:
        prefix = "○ BELUM DICEK"
        css = "play-unknown"
    text = f"{prefix} — {note}" if note else prefix
    return css, text


class NonFocusableButton(Button):
    """Tombol yang bisa diklik mouse/sentuh tapi tidak mengganggu fokus keyboard."""

    can_focus = False


class MovieRow(ListItem):
    """Satu baris film / riwayat di daftar hasil TUI dengan indikator status pemutaran."""

    def __init__(self, movie: MovieItem, extra_badge: str = "") -> None:
        self.movie = movie
        self.extra_badge = extra_badge
        self.playability = movie.playability or "unknown"
        super().__init__()

    def _build_markup(self) -> str:
        dot = _PLAYABILITY_ICONS.get(self.playability, _PLAYABILITY_ICONS["unknown"])
        prov = (
            f"[bold cyan]\\[{escape_markup(self.movie.provider)}][/] "
            if self.movie.provider
            else ""
        )
        meta_parts: list[str] = []
        if self.movie.year:
            meta_parts.append(escape_markup(self.movie.year))
        if self.movie.quality:
            meta_parts.append(escape_markup(self.movie.quality))
        if self.movie.rating:
            meta_parts.append(f"★ {escape_markup(self.movie.rating)}")
        if self.extra_badge:
            meta_parts.append(escape_markup(self.extra_badge))
        meta = f" [dim]({' • '.join(meta_parts)})[/]" if meta_parts else ""
        title_safe = escape_markup(self.movie.title)
        return f"{dot} {prov}[bold]{title_safe}[/]{meta}"

    def compose(self) -> ComposeResult:
        yield Static(self._build_markup(), id="row-text", markup=True)

    def set_playability(self, level: str) -> None:
        self.playability = level
        self.movie.playability = level
        try:
            self.query_one("#row-text", Static).update(self._build_markup())
        except Exception:
            pass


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
        min-width: 16;
        margin-right: 1;
        background: #181d27;
        border: tall #2d3648;
    }

    #search-input:focus {
        border: tall #f59e0b;
    }

    #btn-search {
        width: 8;
        min-width: 8;
        margin-right: 1;
        background: #f59e0b;
        color: #111318;
        text-style: bold;
    }

    #genre-select {
        width: 19;
        margin-right: 1;
    }

    #quality-select {
        width: 15;
    }

    #category-bar {
        height: 3;
        padding: 0 1;
        overflow-x: auto;
        align: left middle;
    }

    #tab-hint {
        width: 5;
        height: 3;
        content-align: center middle;
        color: #64748b;
        margin-right: 1;
    }

    .cat-btn {
        min-width: 10;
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

    #playability-legend {
        background: #12161f;
        color: #94a3b8;
        padding: 0 1;
        height: 1;
        border-bottom: solid #1f2636;
    }

    #list-loading-box {
        height: 1fr;
        align: center middle;
        padding: 2;
        background: #141821;
    }

    #list-spinner {
        height: 3;
        color: #f59e0b;
    }

    #list-loading-text {
        width: 100%;
        text-align: center;
        color: #fbbf24;
        text-style: bold;
        margin-top: 1;
    }

    #list-empty-box {
        height: 1fr;
        align: center middle;
        padding: 2;
        background: #141821;
    }

    #list-empty-card {
        width: auto;
        padding: 1 3;
        border: round #334155;
        background: #181d27;
        color: #cbd5e1;
    }

    #list-empty-card.warn-card {
        border: round #f59e0b;
        color: #fde68a;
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

    #alert-banner {
        height: auto;
        padding: 0 1;
        margin-bottom: 1;
        border: round #334155;
        background: #1a2130;
        color: #e2e8f0;
    }

    #alert-banner.alert-loading {
        border: round #38bdf8;
        background: #102436;
        color: #bae6fd;
        text-style: bold;
    }

    #alert-banner.alert-warning {
        border: round #f59e0b;
        background: #2b2110;
        color: #fde68a;
        text-style: bold;
    }

    #alert-banner.alert-error {
        border: round #ef4444;
        background: #2d1418;
        color: #fecaca;
        text-style: bold;
    }

    #alert-banner.alert-ok {
        border: round #10b981;
        background: #0f2920;
        color: #a7f3d0;
        text-style: bold;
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

    #detail-playability {
        padding: 0 1;
        margin-bottom: 1;
        text-style: bold;
    }

    #detail-playability.play-high {
        background: #0f2920;
        color: #34d399;
    }

    #detail-playability.play-medium {
        background: #2b2110;
        color: #fbbf24;
    }

    #detail-playability.play-low {
        background: #2d1418;
        color: #f87171;
    }

    #detail-playability.play-unknown {
        background: #1e2432;
        color: #94a3b8;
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
        Binding("left", "prev_tab", "← Tab"),
        Binding("right", "next_tab", "Tab →"),
        Binding("/", "focus_search", "Cari"),
        Binding("escape", "focus_list", "Batal", show=False),
        Binding("g", "focus_genre", "Genre"),
        Binding("s", "load_streams", "Server/Sub"),
        Binding("b", "toggle_watchlist", "Watchlist"),
        Binding("ctrl+d", "download_selected", "Unduh"),
        Binding("[", "prev_page", "Prev Hal"),
        Binding("]", "next_page", "Next Hal"),
        Binding("r", "reload_current", "Refresh", show=False),
        Binding("q", "safe_quit", "Keluar"),
        Binding("ctrl+q", "quit", "Keluar", show=False),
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

        self.loaded_streams: list[StreamSource] = []
        self.loaded_streams_key: str = ""
        self.loaded_winner_provider: str = ""
        self.loaded_winner_url: str = ""

        # Cache status playability per URL selama sesi berjalan: url -> (level, note)
        self._playability_cache: dict[str, tuple[str, str]] = {}

        # State animasi spinner & banner peringatan
        self._spinner_idx = 0
        self._spinner_timer: Timer | None = None
        self._spinner_message = ""
        self._list_loading_msg = ""

        self._list_req_id = 0
        self._populating_list = False
        self._last_selected_url = ""
        self._detail_timer: Timer | None = None
        self._busy_playback = False
        self._suppress_genre_event = False
        self._suppress_stream_event = False
        self._suppress_episode_event = False
        self.sub_title = f"{self.provider.name.upper()} • {platform_label(self.platform)}"

    def _is_typing(self) -> bool:
        return isinstance(self.focused, Input)

    def _is_select_focused(self) -> bool:
        return isinstance(self.focused, Select)

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="top-bar"):
            yield Input(
                value=self.initial_query,
                placeholder="Tekan / untuk cari film atau serial...",
                id="search-input",
            )
            yield NonFocusableButton("Cari", id="btn-search")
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
            yield Static("◀/▶", id="tab-hint")
            for key, label in _CATEGORIES:
                classes = "cat-btn active" if key == self.active_category else "cat-btn"
                yield NonFocusableButton(label, id=f"cat-{key}", classes=classes)

        with Horizontal(id="main-body"):
            with Vertical(id="list-pane"):
                yield Label("Memuat daftar film...", id="list-header", markup=False)
                yield Static(
                    "[bold #10b981]●[/] Peluang Tinggi   "
                    "[bold #f59e0b]◐[/] Cek Server   "
                    "[bold #ef4444]✖[/] Rendah/Mati   "
                    "[bold #10b981]✔[/] Terverifikasi",
                    id="playability-legend",
                    markup=True,
                )
                with Vertical(id="list-loading-box", classes="hidden"):
                    yield LoadingIndicator(id="list-spinner")
                    yield Static("Memuat...", id="list-loading-text", markup=False)
                with Center(id="list-empty-box", classes="hidden"):
                    yield Static("", id="list-empty-card", markup=False)
                yield ListView(id="movie-list")
                with Horizontal(id="pagination-bar"):
                    yield NonFocusableButton(
                        "◀ Prev", id="btn-prev-page", classes="page-btn", disabled=True
                    )
                    yield Static(f"Hal. {self.current_page}", id="page-label", markup=False)
                    yield NonFocusableButton("Next ▶", id="btn-next-page", classes="page-btn")

            with Vertical(id="detail-pane"):
                yield Static("", id="alert-banner", classes="hidden", markup=False)
                with Horizontal(id="detail-header"):
                    yield Static("", id="poster-box", classes="hidden")
                    with Vertical(id="detail-head-meta"):
                        yield Static("Pilih film di sebelah kiri", id="detail-title", markup=False)
                        yield Static("", id="detail-meta", markup=False)
                        yield Static("", id="detail-playability", classes="hidden", markup=False)
                        yield Static("", id="detail-resume", classes="hidden", markup=False)
                with VerticalScroll(id="synopsis-scroll"):
                    yield Static(
                        "←/→ pindah tab • ↑/↓ pilih film • Enter putar • / cari • "
                        "g genre • s server/subtitle • Ctrl+D unduh.",
                        id="detail-synopsis",
                        markup=False,
                    )
                yield Label("Episode:", id="episode-label", classes="picker-label hidden", markup=False)
                yield Select([], allow_blank=True, id="episode-select", classes="hidden")
                yield Label("Server / Resolusi:", id="stream-label", classes="picker-label hidden", markup=False)
                yield Select([], allow_blank=True, id="stream-select", classes="hidden")
                yield Label("Subtitle:", id="subtitle-label", classes="picker-label hidden", markup=False)
                yield Select([], allow_blank=True, id="subtitle-select", classes="hidden")
                with Horizontal(id="action-bar"):
                    yield NonFocusableButton("▶ Putar", id="btn-play", disabled=True)
                    yield NonFocusableButton("⚙ Server/Sub", id="btn-streams", disabled=True)
                    yield NonFocusableButton("⬇ Unduh", id="btn-download", disabled=True)
                    yield NonFocusableButton("☆ Simpan", id="btn-watchlist", disabled=True)

        yield Static(
            "Siap • ←/→ pindah tab • ↑/↓ pilih film • Enter putar • / cari",
            id="status-bar",
            markup=False,
        )
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#movie-list", ListView).focus()
        if self.initial_query:
            self._start_search(self.initial_query, page=self.current_page)
        elif self.initial_genre:
            self._start_genre(self.initial_genre, page=self.current_page)
        else:
            self._load_category("trending", page=self.current_page)

    # ------------------------------------------------------------------
    # Visual Loading, Alert Banners, & Playability Indicators
    # ------------------------------------------------------------------
    def _set_status(self, message: str) -> None:
        self.query_one("#status-bar", Static).update(message)

    def _tick_spinner(self) -> None:
        self._spinner_idx = (self._spinner_idx + 1) % len(_SPINNER_FRAMES)
        frame = _SPINNER_FRAMES[self._spinner_idx]
        if self._spinner_message:
            banner = self.query_one("#alert-banner", Static)
            banner.update(f"{frame} {self._spinner_message}")
        if self._list_loading_msg:
            self.query_one("#list-loading-text", Static).update(
                f"{frame} {self._list_loading_msg}"
            )

    def _ensure_spinner_running(self) -> None:
        if self._spinner_timer is None:
            self._spinner_timer = self.set_interval(0.1, self._tick_spinner)

    def _stop_spinner_if_idle(self) -> None:
        if not self._spinner_message and not self._list_loading_msg:
            if self._spinner_timer is not None:
                self._spinner_timer.stop()
                self._spinner_timer = None

    def _show_list_loading(self, message: str) -> None:
        self._list_loading_msg = message
        self.query_one("#movie-list", ListView).add_class("hidden")
        self.query_one("#list-empty-box", Center).add_class("hidden")
        loading_box = self.query_one("#list-loading-box", Vertical)
        loading_box.remove_class("hidden")
        frame = _SPINNER_FRAMES[self._spinner_idx]
        self.query_one("#list-loading-text", Static).update(f"{frame} {message}")
        self._ensure_spinner_running()

    def _hide_list_loading(self) -> None:
        self._list_loading_msg = ""
        self.query_one("#list-loading-box", Vertical).add_class("hidden")
        self._stop_spinner_if_idle()

    def _show_empty_art(self, kind: str, custom_msg: str = "") -> None:
        self.query_one("#movie-list", ListView).add_class("hidden")
        self.query_one("#list-loading-box", Vertical).add_class("hidden")
        empty_box = self.query_one("#list-empty-box", Center)
        card = self.query_one("#list-empty-card", Static)
        art = _EMPTY_ART.get(kind, _EMPTY_ART["empty"])
        if custom_msg:
            art = f"{art}\n\n{custom_msg}"
        card.update(art)
        if kind == "warning":
            card.add_class("warn-card")
        else:
            card.remove_class("warn-card")
        empty_box.remove_class("hidden")

    def _show_alert(self, kind: str, message: str, *, toast: bool = False) -> None:
        """Menampilkan banner visual di panel detail ('loading' | 'warning' | 'error' | 'ok')."""
        banner = self.query_one("#alert-banner", Static)
        for cls in ("alert-loading", "alert-warning", "alert-error", "alert-ok"):
            banner.remove_class(cls)

        if kind == "loading":
            self._spinner_message = message
            banner.add_class("alert-loading")
            frame = _SPINNER_FRAMES[self._spinner_idx]
            banner.update(f"{frame} {message}")
            banner.remove_class("hidden")
            self._ensure_spinner_running()
            return

        self._spinner_message = ""
        self._stop_spinner_if_idle()
        icon_map = {
            "warning": "⚠",
            "error": "✖",
            "ok": "✔",
        }
        cls_map = {
            "warning": "alert-warning",
            "error": "alert-error",
            "ok": "alert-ok",
        }
        banner.add_class(cls_map.get(kind, "alert-ok"))
        banner.update(f"{icon_map.get(kind, 'ℹ')} {message}")
        banner.remove_class("hidden")

        if toast:
            sev = "warning" if kind == "warning" else ("error" if kind == "error" else "information")
            self.notify(message, severity=sev, timeout=4)

    def _hide_alert(self) -> None:
        self._spinner_message = ""
        self._stop_spinner_if_idle()
        self.query_one("#alert-banner", Static).add_class("hidden")

    def _update_playability_status(
        self, movie_url: str, level: str, note: str = "", *, cache: bool = True
    ) -> None:
        if cache and level in ("verified", "high", "medium", "low"):
            self._playability_cache[movie_url] = (level, note)

        # Perbarui titik indikator di MovieRow yang cocok
        lv = self.query_one("#movie-list", ListView)
        for child in lv.children:
            if isinstance(child, MovieRow) and child.movie.url == movie_url:
                child.set_playability(level)
                child.movie.playability_note = note

        # Perbarui pill status di panel detail jika film sedang dipilih
        if self.selected_movie and self.selected_movie.url == movie_url:
            badge = self.query_one("#detail-playability", Static)
            for cls in ("play-high", "play-medium", "play-low", "play-unknown"):
                badge.remove_class(cls)
            css_cls, label_txt = format_playability_badge(level, note)
            badge.add_class(css_cls)
            badge.update(label_txt)
            badge.remove_class("hidden")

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
                btn.scroll_visible(animate=False)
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
        req_id: int,
        items: list[MovieItem],
        header_text: str,
        badges: dict[str, str] | None = None,
        *,
        focus_list: bool = False,
        empty_kind: str = "empty",
        empty_msg: str = "",
    ) -> None:
        if req_id != self._list_req_id:
            return

        self._hide_list_loading()
        self.current_items = items
        self.query_one("#list-header", Label).update(header_text)
        lv = self.query_one("#movie-list", ListView)
        self._populating_list = True
        try:
            lv.clear()
            badge_map = badges or {}
            for item in items:
                if item.url in self._playability_cache:
                    cached_lvl, cached_note = self._playability_cache[item.url]
                    item.playability = cached_lvl
                    item.playability_note = cached_note
                lv.append(MovieRow(item, extra_badge=badge_map.get(item.url, "")))
            if items:
                lv.index = 0
        finally:
            self._populating_list = False

        self._update_pagination_ui()

        if items:
            self.query_one("#list-empty-box", Center).add_class("hidden")
            lv.remove_class("hidden")
            if focus_list or (not self._is_typing() and not self._is_select_focused()):
                lv.focus()
            self._last_selected_url = ""
            self._select_movie(items[0], immediate=True)
        else:
            self.selected_movie = None
            self.selected_details = None
            self._last_selected_url = ""
            self._show_empty_art(empty_kind, empty_msg)
            self._render_empty_detail("Tidak ada film ditemukan.")

    def _render_empty_detail(self, msg: str) -> None:
        self._clear_stream_pickers()
        self.query_one("#poster-box", Static).add_class("hidden")
        self.query_one("#detail-title", Static).update(msg)
        self.query_one("#detail-meta", Static).update("")
        self.query_one("#detail-playability", Static).add_class("hidden")
        self.query_one("#detail-resume", Static).add_class("hidden")
        self.query_one("#detail-synopsis", Static).update("")
        self.query_one("#episode-label", Label).add_class("hidden")
        self.query_one("#episode-select", Select).add_class("hidden")
        self.query_one("#btn-play", Button).disabled = True
        self.query_one("#btn-streams", Button).disabled = True
        self.query_one("#btn-download", Button).disabled = True
        self.query_one("#btn-watchlist", Button).disabled = True

    def _select_movie(self, movie: MovieItem, *, immediate: bool = False) -> None:
        if movie.url == self._last_selected_url and self.selected_movie is not None:
            return
        self._last_selected_url = movie.url
        self.selected_movie = movie
        self.selected_details = None
        self.current_episodes = []
        self._clear_stream_pickers()
        self._hide_alert()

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

        # Tampilkan indikator peluang pemutaran langsung dari metadata / cache
        cached = self._playability_cache.get(movie.url)
        if cached:
            self._update_playability_status(movie.url, cached[0], cached[1], cache=False)
        else:
            self._update_playability_status(
                movie.url,
                movie.playability or "unknown",
                movie.playability_note,
                cache=False,
            )

        hist = self.history.get(movie.url)
        resume_widget = self.query_one("#detail-resume", Static)
        if hist and hist.resume_seconds() >= 10:
            resume_widget.update(f"🕒 Lanjut dari {hist.progress_label()}")
            resume_widget.remove_class("hidden")
        else:
            resume_widget.add_class("hidden")

        self.query_one("#detail-synopsis", Static).update("Memuat detail & status server...")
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
        else:
            poster_box.add_class("hidden")

        if self._detail_timer is not None:
            self._detail_timer.stop()
            self._detail_timer = None

        def kick_workers() -> None:
            if not self.selected_movie or self.selected_movie.url != movie.url:
                return
            if self.enable_poster and movie.poster:
                self._load_poster_worker(movie.url, movie.poster)
            self._load_details_worker(movie)

        if immediate:
            kick_workers()
        else:
            self._detail_timer = self.set_timer(0.12, kick_workers)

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
                f"Detail tidak tersedia ({err or 'tekan Enter untuk langsung memutar'})."
            )
            return

        self.selected_details = details
        if self.enable_poster and not self.selected_movie.poster and details.poster:
            self._load_poster_worker(movie_url, details.poster)

        # Perbarui indikator playability dari hasil inspeksi detail (kecuali sudah terverifikasi)
        existing_cache = self._playability_cache.get(movie_url)
        if details.playability != "unknown" and (
            not existing_cache or existing_cache[0] != "verified"
        ):
            self._update_playability_status(
                movie_url, details.playability, details.playability_note, cache=True
            )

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
            or "Sinopsis belum tersedia. Tekan Enter untuk putar atau s untuk pilih server & subtitle."
        )

        ep_label = self.query_one("#episode-label", Label)
        ep_select = self.query_one("#episode-select", Select)
        if details.episodes:
            self.current_episodes = details.episodes
            options = [
                (ep.display_label(), str(idx))
                for idx, ep in enumerate(details.episodes)
            ]
            self._suppress_episode_event = True
            try:
                ep_select.set_options(options)
                ep_select.value = "0"
            finally:
                self._suppress_episode_event = False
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
        parent_url: str,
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
            self._update_playability_status(
                parent_url, "low", "Stream aktif tidak ditemukan di semua provider"
            )
            self._show_alert(
                "error",
                "Tidak ditemukan stream aktif untuk film/episode ini.",
                toast=True,
            )
            self._set_status("Tidak ditemukan stream aktif untuk film/episode ini.")
            return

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
        try:
            stream_select.set_options(
                [(st.display_label(), str(idx)) for idx, st in enumerate(ordered)]
            )
            stream_select.value = "0"
        finally:
            self._suppress_stream_event = False
        stream_label.update(f"Server / Resolusi [{winner}] ({len(ordered)} aktif):")
        stream_label.remove_class("hidden")
        stream_select.remove_class("hidden")

        self._populate_subtitle_picker(ordered[0])
        sub_note = " + Sub Indo" if ordered[0].subtitles else ""
        self._update_playability_status(
            parent_url,
            "verified",
            f"{len(ordered)} stream aktif dari [{winner}]{sub_note}",
        )
        self._show_alert(
            "ok",
            f"{len(ordered)} stream aktif siap diputar [{winner}]{sub_note} — tekan Enter!",
        )
        self._set_status(
            f"Siap diputar: {len(ordered)} stream aktif dari [{winner}] • tekan Enter untuk putar."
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

    def _next_list_req(self) -> int:
        self._list_req_id += 1
        return self._list_req_id

    def _cooldown_suffix(self) -> str:
        if isinstance(self.provider, AutoProvider):
            cd = self.provider.health.cooldown_providers()
            if cd:
                return f" • cooldown: {', '.join(cd)}"
        return ""

    def _load_category(self, category: str, *, page: int = 1) -> None:
        req_id = self._next_list_req()
        self.active_category = category
        self.current_page = max(1, page)
        self._set_active_category_button(category)
        if self.selected_genre != "all":
            self.selected_genre = "all"
            self._suppress_genre_event = True
            try:
                self.query_one("#genre-select", Select).value = "all"
            finally:
                self._suppress_genre_event = False

        if category == "watchlist":
            self.view_mode = "watchlist"
            entries = self.watchlist.list_entries()
            items = [e.to_movie_item() for e in entries]
            self._populate_movie_list(
                req_id,
                items,
                f"Watchlist ({len(items)} film)",
                empty_kind="empty",
                empty_msg="Watchlist masih kosong.",
            )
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
                    playability="high" if e.provider == "moviebox" else "medium",
                )
                for e in entries
            ]
            badges = {e.url: e.progress_label() for e in entries}
            self._populate_movie_list(
                req_id,
                items,
                f"Riwayat Tontonan ({len(items)})",
                badges=badges,
                empty_kind="empty",
                empty_msg="Belum ada riwayat tontonan.",
            )
            self._set_status(f"Menampilkan {len(items)} riwayat tontonan.")
            return

        self.view_mode = "catalog"
        label_map = dict(_CATEGORIES)
        title = label_map.get(category, category)
        if isinstance(self.provider, AutoProvider):
            cached = self.provider.peek_catalog(category, page=self.current_page)
            if cached is not None:
                self._populate_movie_list(
                    req_id,
                    cached,
                    f"{title} — Hal. {self.current_page} ({len(cached)} film)",
                )
                self._set_status(
                    f"{title} Hal. {self.current_page} ({len(cached)} film • cache){self._cooldown_suffix()}"
                )
                return

        self._show_list_loading(f"Memuat {title} (Hal. {self.current_page})...")
        self._load_catalog_worker(req_id, category, page=self.current_page)

    def _start_genre(self, genre: str, *, country: str = "All", page: int = 1) -> None:
        req_id = self._next_list_req()
        self.view_mode = "genre"
        self.current_page = max(1, page)
        extra = f" ({country})" if country != "All" else ""
        if isinstance(self.provider, AutoProvider):
            cached = self.provider.peek_genre(genre, country=country, page=self.current_page)
            if cached is not None:
                self._set_active_category_button(None)
                self._populate_movie_list(
                    req_id,
                    cached,
                    f"Genre: {genre}{extra} — Hal. {self.current_page} ({len(cached)} film)",
                    focus_list=True,
                )
                self._set_status(
                    f"Genre {genre}{extra} Hal. {self.current_page} ({len(cached)} film • cache){self._cooldown_suffix()}"
                )
                return

        self._show_list_loading(f"Memuat genre {genre}{extra} (Hal. {self.current_page})...")
        self._load_genre_worker(req_id, genre, country=country, page=self.current_page)

    def _start_search(self, query: str, *, page: int = 1, focus_list: bool = False) -> None:
        req_id = self._next_list_req()
        self.view_mode = "search"
        self.current_query = query
        self.current_page = max(1, page)
        if isinstance(self.provider, AutoProvider):
            cached = self.provider.peek_search(query, page=self.current_page)
            if cached is not None:
                self._set_active_category_button(None)
                self._populate_movie_list(
                    req_id,
                    cached,
                    f"Hasil '{query}' — Hal. {self.current_page} ({len(cached)} ditemukan)",
                    focus_list=focus_list,
                )
                self._set_status(
                    f"Hasil '{query}' Hal. {self.current_page}: {len(cached)} film (cache){self._cooldown_suffix()}"
                )
                return

        self._show_list_loading(f"Mencari '{query}' di semua provider...")
        self._run_search_worker(req_id, query, page=self.current_page, focus_list=focus_list)

    @work(thread=True, exclusive=True, group="listing")
    def _load_catalog_worker(self, req_id: int, category: str, page: int = 1) -> None:
        label_map = dict(_CATEGORIES)
        title = label_map.get(category, category)
        self.call_from_thread(self._set_status, f"Memuat {title} (Hal. {page})...")
        try:
            items = self.provider.get_catalog(category, page=page)
            self.call_from_thread(
                self._populate_movie_list,
                req_id,
                items,
                f"{title} — Hal. {page} ({len(items)} film)",
                empty_kind="warning" if not items else "empty",
                empty_msg=f"Katalog {title} Hal. {page} tidak mengembalikan hasil.",
            )
            self.call_from_thread(
                self._set_status,
                f"{title} Hal. {page} dimuat ({len(items)} film) • ←/→ pindah tab • Enter putar{self._cooldown_suffix()}",
            )
        except Exception as exc:
            self.call_from_thread(
                self._populate_movie_list,
                req_id,
                [],
                f"Gagal memuat {title}",
                empty_kind="warning",
                empty_msg=str(exc),
            )
            self.call_from_thread(self._set_status, f"Error katalog: {exc}")
            self.call_from_thread(self._show_alert, "warning", f"Gagal memuat {title}: {exc}", toast=True)

    @work(thread=True, exclusive=True, group="listing")
    def _load_genre_worker(
        self, req_id: int, genre: str, country: str = "All", page: int = 1
    ) -> None:
        self.call_from_thread(self._set_active_category_button, None)
        label_extra = f" ({country})" if country != "All" else ""
        self.call_from_thread(
            self._set_status,
            f"Memuat genre '{genre}'{label_extra} (Hal. {page})...",
        )
        try:
            items = self.provider.get_by_genre(genre, country=country, page=page)
            self.call_from_thread(
                self._populate_movie_list,
                req_id,
                items,
                f"Genre: {genre}{label_extra} — Hal. {page} ({len(items)} film)",
                focus_list=True,
                empty_kind="search",
                empty_msg=f"Tidak ada film genre {genre}{label_extra} di Hal. {page}.",
            )
            self.call_from_thread(
                self._set_status,
                f"Genre {genre}{label_extra} Hal. {page} dimuat ({len(items)} film){self._cooldown_suffix()}",
            )
        except Exception as exc:
            self.call_from_thread(
                self._populate_movie_list,
                req_id,
                [],
                f"Gagal memuat genre {genre}",
                empty_kind="warning",
                empty_msg=str(exc),
            )
            self.call_from_thread(self._set_status, f"Error genre: {exc}")
            self.call_from_thread(self._show_alert, "warning", f"Gagal memuat genre: {exc}", toast=True)

    @work(thread=True, exclusive=True, group="listing")
    def _run_search_worker(
        self, req_id: int, query: str, page: int = 1, focus_list: bool = False
    ) -> None:
        self.call_from_thread(self._set_active_category_button, None)
        self.call_from_thread(
            self._set_status,
            f"Mencari '{query}' (Hal. {page}) di semua provider...",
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
                req_id,
                items,
                f"Hasil '{query}' — Hal. {page} ({len(items)} ditemukan)",
                focus_list=focus_list,
                empty_kind="search",
                empty_msg=f"Kata kunci: '{query}'",
            )
            if not items:
                self.call_from_thread(
                    self._show_alert,
                    "warning",
                    f"Tidak ditemukan hasil untuk '{query}'.",
                    toast=True,
                )
            self.call_from_thread(
                self._set_status,
                f"Selesai mencari '{query}' Hal. {page}: {len(items)} hasil{err_note}{self._cooldown_suffix()}.",
            )
        except Exception as exc:
            self.call_from_thread(
                self._populate_movie_list,
                req_id,
                [],
                f"Pencarian '{query}' gagal",
                empty_kind="warning",
                empty_msg=str(exc),
            )
            self.call_from_thread(self._set_status, f"Pencarian gagal: {exc}")
            self.call_from_thread(self._show_alert, "error", f"Pencarian gagal: {exc}", toast=True)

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
    def _fetch_streams_worker(
        self, parent_url: str, target_movie: MovieItem, display_title: str
    ) -> None:
        self.call_from_thread(
            self._show_alert,
            "loading",
            f"Memeriksa server & subtitle untuk '{display_title}'...",
        )
        self.call_from_thread(
            self._set_status,
            f"Memuat daftar server & subtitle untuk '{display_title}'...",
        )
        try:
            def on_progress(msg: str) -> None:
                self.call_from_thread(self._set_status, msg)
                if "failover" in msg.lower() or "tidak menghasilkan" in msg.lower():
                    self.call_from_thread(self._show_alert, "loading", msg)

            if isinstance(self.provider, AutoProvider):
                streams, winner, win_url = self.provider.get_streams_with_failover(
                    target_movie, on_status=on_progress
                )
            else:
                streams = self.provider.get_streams(target_movie.url)
                winner = self.provider.name
                win_url = target_movie.url
            self.call_from_thread(
                self._apply_loaded_streams, parent_url, target_movie.url, streams, winner, win_url
            )
        except Exception as exc:
            self.call_from_thread(
                self._show_alert, "error", f"Gagal memuat server/sub: {exc}", toast=True
            )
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
        parent_url = self.selected_movie.url if self.selected_movie else ""
        target_movie, display_title = self._current_target_movie()
        if not target_movie:
            return
        self._busy_playback = True
        try:
            stream: StreamSource | None = None
            winner = target_movie.provider or self.provider.name
            win_url = target_movie.url

            if self.loaded_streams and self.loaded_streams_key == target_movie.url:
                stream = self._selected_stream_with_chosen_sub()
                winner = self.loaded_winner_provider or winner
                win_url = self.loaded_winner_url or win_url
            else:
                action_word = "Menyiapkan unduhan" if download else "Mengekstrak stream"
                self.call_from_thread(
                    self._show_alert, "loading", f"{action_word} '{display_title}'..."
                )
                self.call_from_thread(self._set_status, f"{action_word} untuk '{display_title}'...")

                def on_progress(msg: str) -> None:
                    self.call_from_thread(self._set_status, msg)
                    self.call_from_thread(self._show_alert, "loading", msg)

                if isinstance(self.provider, AutoProvider):
                    streams, winner, win_url = self.provider.get_streams_with_failover(
                        target_movie, on_status=on_progress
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
                    self._update_playability_status,
                    parent_url,
                    "low",
                    "Tidak ditemukan stream aktif",
                )
                self.call_from_thread(
                    self._show_alert,
                    "error",
                    f"Tidak ada stream aktif untuk '{display_title}'. Coba judul/provider lain.",
                    toast=True,
                )
                self.call_from_thread(
                    self._set_status,
                    f"Gagal: tidak ditemukan stream aktif untuk '{display_title}'.",
                )
                return

            self.call_from_thread(
                self._update_playability_status,
                parent_url,
                "verified",
                f"Terverifikasi aktif [{winner}] ({stream.quality})",
            )
            self.call_from_thread(self._hide_alert)

            prev_entry = self.history.get(win_url)
            start_pos = prev_entry.resume_seconds() if (prev_entry and not download) else 0.0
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
            self.call_from_thread(
                self._show_alert, "error", f"Error ekstraksi: {exc}", toast=True
            )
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
                    kind = "ok" if rc == 0 else "warning"
                    self._show_alert(
                        kind, f"Unduhan '{display_title}' selesai (exit={rc}).", toast=True
                    )
                    self._set_status(f"Unduhan '{display_title}' selesai (exit={rc}).")
                    return

                res = play_stream(
                    stream,
                    self.config,
                    title=media_title,
                    start_seconds=start_pos,
                    debug=self.debug_logger,
                )

            if res.returncode != 0:
                self._show_alert(
                    "error",
                    f"Player ({res.backend}) gagal/keluar (kode {res.returncode}). Tekan 's' untuk coba server lain.",
                    toast=True,
                )
                self._set_status(
                    f"Player ({res.backend}) keluar dengan error kode {res.returncode} — coba tekan s untuk pilih server lain."
                )
                return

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
                self._last_selected_url = ""
                self._select_movie(self.selected_movie, immediate=True)
        except Exception as exc:
            self._show_alert("error", f"Gagal memutar: {exc}", toast=True)
            self._set_status(f"Gagal memutar: {exc}")

    # ------------------------------------------------------------------
    # Event Handlers & Key Actions
    # ------------------------------------------------------------------
    @on(Input.Submitted, "#search-input")
    def _on_search_submitted(self, event: Input.Submitted) -> None:
        q = event.value.strip()
        if q:
            self._start_search(q, page=1, focus_list=True)
        else:
            self.action_focus_list()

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
            self._start_genre(val, country=country, page=1)

    @on(Select.Changed, "#quality-select")
    def _on_quality_changed(self, event: Select.Changed) -> None:
        if event.value not in (None, Select.BLANK):
            self.selected_quality = str(event.value)
            self._set_status(f"Preferensi kualitas diubah ke {self.selected_quality}.")
            self.notify(f"Kualitas preferensi: {self.selected_quality}", timeout=2)

    @on(Select.Changed, "#episode-select")
    def _on_episode_changed(self, event: Select.Changed) -> None:
        if self._suppress_episode_event:
            return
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
        if self._populating_list:
            return
        if isinstance(event.item, MovieRow):
            self._select_movie(event.item.movie, immediate=False)

    @on(ListView.Selected, "#movie-list")
    def _on_movie_selected(self, event: ListView.Selected) -> None:
        if self._populating_list:
            return
        if isinstance(event.item, MovieRow):
            self.selected_movie = event.item.movie
            self._playback_worker(download=False)

    @on(Button.Pressed)
    def _on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "btn-search":
            q = self.query_one("#search-input", Input).value.strip()
            if q:
                self._start_search(q, page=1, focus_list=True)
        elif bid == "btn-play":
            if self.selected_movie:
                self._playback_worker(download=False)
        elif bid == "btn-streams":
            self.action_load_streams()
        elif bid == "btn-download":
            if self.selected_movie:
                self._playback_worker(download=True)
        elif bid == "btn-watchlist":
            self.action_toggle_watchlist()
        elif bid == "btn-prev-page":
            self.action_prev_page()
        elif bid == "btn-next-page":
            self.action_next_page()
        elif bid.startswith("cat-"):
            self._load_category(bid.removeprefix("cat-"), page=1)

    def _step_category(self, delta: int) -> None:
        if self._is_typing() or self._is_select_focused():
            return
        try:
            idx = _CATEGORY_KEYS.index(self.active_category)
        except ValueError:
            idx = 0
        next_idx = (idx + delta) % len(_CATEGORY_KEYS)
        self._load_category(_CATEGORY_KEYS[next_idx], page=1)

    def action_prev_tab(self) -> None:
        self._step_category(-1)

    def action_next_tab(self) -> None:
        self._step_category(1)

    def _go_to_page(self, new_page: int) -> None:
        if self.view_mode in ("watchlist", "history"):
            return
        target = max(1, new_page)
        if target == self.current_page:
            return
        if self.view_mode == "genre" and self.selected_genre != "all":
            country = "Indonesia" if self.active_category == "indonesia" else "All"
            self._start_genre(self.selected_genre, country=country, page=target)
        elif self.view_mode == "search" and self.current_query:
            self._start_search(self.current_query, page=target)
        else:
            self._load_category(self.active_category or "trending", page=target)

    def action_prev_page(self) -> None:
        if self._is_typing():
            return
        if self.current_page > 1:
            self._go_to_page(self.current_page - 1)

    def action_next_page(self) -> None:
        if self._is_typing():
            return
        if self.current_items:
            self._go_to_page(self.current_page + 1)

    def action_focus_search(self) -> None:
        if self._is_typing():
            return
        self.query_one("#search-input", Input).focus()

    def action_focus_list(self) -> None:
        self.query_one("#movie-list", ListView).focus()

    def action_focus_genre(self) -> None:
        if self._is_typing():
            return
        sel = self.query_one("#genre-select", Select)
        sel.focus()
        sel.action_show_overlay()

    def action_load_streams(self) -> None:
        if self._is_typing() or not self.selected_movie:
            return
        parent_url = self.selected_movie.url
        target_movie, display_title = self._current_target_movie()
        if target_movie:
            self._fetch_streams_worker(parent_url, target_movie, display_title)

    def action_download_selected(self) -> None:
        if self._is_typing():
            return
        if self.selected_movie:
            self._playback_worker(download=True)

    def action_toggle_watchlist(self) -> None:
        if self._is_typing() or not self.selected_movie:
            return
        added = self.watchlist.toggle(self.selected_movie)
        btn = self.query_one("#btn-watchlist", Button)
        btn.label = "★ Tersimpan" if added else "☆ Simpan"
        msg = f"'{self.selected_movie.title}' " + (
            "ditambahkan ke Watchlist." if added else "dihapus dari Watchlist."
        )
        self._set_status(msg)
        self.notify(msg, timeout=2.5)
        if self.active_category == "watchlist":
            self._load_category("watchlist")

    def action_reload_current(self) -> None:
        if self._is_typing():
            return
        self.provider.clear_cache()
        self._playability_cache.clear()
        self._last_selected_url = ""
        self.notify("Cache & status provider di-reset, memuat ulang...", timeout=2.5)
        if self.view_mode == "genre" and self.selected_genre != "all":
            country = "Indonesia" if self.active_category == "indonesia" else "All"
            self._start_genre(self.selected_genre, country=country, page=self.current_page)
        elif self.view_mode == "search" and self.current_query:
            self._start_search(self.current_query, page=self.current_page)
        else:
            self._load_category(self.active_category or "trending", page=self.current_page)

    def action_safe_quit(self) -> None:
        if self._is_typing():
            return
        self.exit()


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
