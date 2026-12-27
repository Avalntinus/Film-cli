#!/usr/bin/env python3
"""film-cli — Cari dan tonton film (Indonesia & luar sub-Indo) dari terminal via mpv & fzf."""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import replace
from pathlib import Path

from config_loader import AppConfig, load_config
from history import HistoryEntry, HistoryStore, format_timestamp
from player import download_stream, play_stream
from providers import AVAILABLE_PROVIDERS, create_provider
from providers.auto import AutoProvider
from providers.base import (
    DebugLogger,
    EmbedServer,
    MovieItem,
    StreamSource,
    SubtitleTrack,
)
from providers.indo_scraper import IndoScraper
from providers.muvipro import MuviproProvider
from ui import select_item

_QUALITY_NUM_RE = re.compile(r"(\d{3,4})")


def _quality_value(quality: str) -> int:
    m = _QUALITY_NUM_RE.search(quality or "")
    if m:
        return int(m.group(1))
    low = (quality or "").lower()
    if "fhd" in low:
        return 1080
    if "hd" in low:
        return 720
    if "sd" in low:
        return 480
    return 0


def pick_best_stream(
    streams: list[StreamSource],
    preferred_quality: str,
    *,
    interactive: bool,
    fzf_path: str,
    use_fzf: bool,
) -> StreamSource | None:
    """Memilih stream sesuai preferensi kualitas (-q) atau menampilkan menu pilihan."""
    if not streams:
        return None
    if len(streams) == 1:
        return streams[0]

    pref = (preferred_quality or "").strip().lower()

    def rank_key(s: StreamSource) -> tuple[int, int]:
        q_val = _quality_value(s.quality)
        if pref in ("best", "highest", "max"):
            return (0, -q_val)
        if pref in ("worst", "lowest", "min"):
            return (0, q_val if q_val > 0 else 99999)
        target = _quality_value(pref)
        if target > 0:
            if q_val == target:
                return (0, 0)
            if q_val > 0:
                return (1, abs(q_val - target))
            return (2, 0)
        return (1, -q_val)

    ranked = sorted(streams, key=rank_key)

    if not interactive:
        return ranked[0]

    return select_item(
        ranked,
        label_fn=lambda s: s.display_label(),
        prompt="Resolusi/Stream >",
        header=f"Pilih stream (preferensi: {preferred_quality})",
        fzf_path=fzf_path,
        use_fzf=use_fzf,
    )


def _extract_from_single_provider(
    provider,
    movie_url: str,
    *,
    config: AppConfig,
    use_fzf: bool,
    debug: DebugLogger,
) -> tuple[str, str, str, list[StreamSource]]:
    """Mengambil detail film/episode & mengekstrak stream dari satu provider tunggal."""
    details = provider.get_details(movie_url)
    title = details.title
    year = details.year
    target_url = details.url

    if details.episodes:
        chosen_ep = select_item(
            details.episodes,
            label_fn=lambda e: e.display_label(),
            prompt="Episode >",
            header=f"{title} — Pilih Episode ({len(details.episodes)} eps)",
            fzf_path=config.fzf_path,
            use_fzf=use_fzf,
        )
        if not chosen_ep:
            return title, year, target_url, []
        target_url = chosen_ep.url
        title = f"{title} - {chosen_ep.display_label()}"
        details = provider.get_details(target_url)

    if not details.servers:
        debug.log("CLI", "Tidak ada daftar server terpisah, langsung mengekstrak stream...")
        return title, year, target_url, provider.get_streams(target_url)

    # Jika provider punya 1 server (mis. MovieBox API) atau bukan server-picker manual
    if len(details.servers) == 1 or not isinstance(provider, (IndoScraper, MuviproProvider)):
        print(f"Mengekstrak stream dari [{provider.name}]...")
        return title, year, target_url, provider.get_streams(target_url)

    # Multi-server interaktif dengan opsi otomatis coba semua server
    all_option = EmbedServer(name="[Otomatis] Coba semua server", url="__ALL__")
    options = [all_option] + list(details.servers)

    while True:
        chosen_server = select_item(
            options,
            label_fn=lambda s: f"{s.name} [{s.quality}]" if s.quality else s.name,
            prompt="Server >",
            header=f"{title} ({year})" if year else title,
            fzf_path=config.fzf_path,
            use_fzf=use_fzf,
        )
        if not chosen_server:
            return title, year, target_url, []

        if chosen_server.url == "__ALL__":
            print(f"Mengekstrak dari {len(details.servers)} server di [{provider.name}]...")
            return title, year, target_url, provider.get_streams(target_url)

        print(f"Mengekstrak stream dari {chosen_server.name}...")
        streams = provider.get_streams_from_server(
            chosen_server,
            page_referer=details.url,
            extra_subtitles=details.subtitles,
        )
        if streams:
            return title, year, target_url, streams

        print(
            f"Stream tidak ditemukan di {chosen_server.name}. "
            "Silakan pilih server lain (atau jalankan dengan --playwright / --debug)."
        )
        options = [o for o in options if o.url != chosen_server.url]
        if len(options) <= 1:
            return title, year, target_url, []


def _extract_auto_with_episodes_and_failover(
    auto_provider: AutoProvider,
    movie: MovieItem,
    *,
    config: AppConfig,
    use_fzf: bool,
    debug: DebugLogger,
) -> tuple[str, str, str, str, list[StreamSource]]:
    """Alur full-otomatis: cek episode jika serial, lalu ekstrak + failover otomatis antar provider."""
    sub = auto_provider.get_subprovider(movie.provider, movie.url)
    title = movie.title
    year = movie.year
    target_movie = movie

    try:
        details = sub.get_details(movie.url)
        title = title or details.title
        year = year or details.year
        if details.episodes:
            chosen_ep = select_item(
                details.episodes,
                label_fn=lambda e: e.display_label(),
                prompt="Episode >",
                header=f"{title} [{sub.name}] — Pilih Episode ({len(details.episodes)} eps)",
                fzf_path=config.fzf_path,
                use_fzf=use_fzf,
            )
            if not chosen_ep:
                return title, year, sub.name, movie.url, []
            title = f"{title} - {chosen_ep.display_label()}"
            target_movie = MovieItem(
                title=title,
                url=chosen_ep.url,
                year=year,
                quality=movie.quality,
                rating=movie.rating,
                provider=sub.name,
            )
    except Exception as exc:
        debug.log("AUTO", f"get_details di [{sub.name}] gagal ({exc}), lanjut ke failover...")

    streams, winning_provider, winning_url = auto_provider.get_streams_with_failover(
        target_movie,
        on_status=lambda msg: print(msg),
    )
    return title, year, winning_provider, winning_url, streams


def _run_playback_or_download(
    *,
    stream: StreamSource,
    title: str,
    movie_url: str,
    year: str,
    provider_name: str,
    config: AppConfig,
    history: HistoryStore,
    download: bool,
    output_dir: Path | None,
    start_seconds: float,
    debug: DebugLogger,
) -> int:
    if download:
        return download_stream(
            stream,
            config,
            title=f"{title} ({year})" if year else title,
            output_dir=output_dir,
            debug=debug,
        )

    resume_note = (
        f" (mulai dari {format_timestamp(start_seconds)})" if start_seconds >= 5 else ""
    )
    print(f"Memutar [{provider_name}]: {title} [{stream.quality}]{resume_note}")
    if stream.subtitles:
        print(f"Subtitle: {stream.subtitles[0].label} ({stream.subtitles[0].url})")

    result = play_stream(
        stream,
        config,
        title=f"{title} ({year})" if year else title,
        start_seconds=start_seconds,
        debug=debug,
    )

    history.record(
        HistoryEntry(
            title=title,
            url=movie_url,
            provider=provider_name,
            year=year,
            quality=stream.quality,
            server_name=stream.server_name,
            stream_url=stream.url,
            referer=stream.referer,
            user_agent=stream.user_agent or config.user_agent,
            headers=dict(stream.headers),
            subtitle_url=stream.subtitles[0].url if stream.subtitles else "",
            position_seconds=result.position_seconds,
            duration_seconds=result.duration_seconds,
        )
    )
    if result.position_seconds >= 5:
        print(f"Posisi terakhir tersimpan di {format_timestamp(result.position_seconds)}.")
    return result.returncode


def _handle_history_flow(
    args: argparse.Namespace,
    config: AppConfig,
    history: HistoryStore,
    debug: DebugLogger,
) -> int:
    entries = history.list_entries()
    if not entries:
        print("Riwayat tontonan masih kosong.")
        return 0

    chosen = select_item(
        entries,
        label_fn=lambda e: e.display_label(),
        prompt="Lanjut nonton >",
        header="Riwayat Tontonan",
        fzf_path=config.fzf_path,
        use_fzf=not args.no_fzf,
    )
    if not chosen:
        return 0

    provider = create_provider(
        config,
        provider_name=args.provider or "auto",
        mirror_override=args.mirror,
        use_playwright=True if args.playwright else None,
        sync_mirrors=args.sync_mirrors,
        verify_streams=False if args.no_verify else None,
        debug=args.debug,
    )

    stream: StreamSource | None = None
    winning_provider = chosen.provider
    winning_url = chosen.url
    try:
        print(f"Mengambil ulang link stream terbaru untuk '{chosen.title}'...")
        if isinstance(provider, AutoProvider):
            movie_item = MovieItem(
                title=chosen.title,
                url=chosen.url,
                year=chosen.year,
                quality=chosen.quality,
                provider=chosen.provider,
            )
            fresh_streams, winning_provider, winning_url = provider.get_streams_with_failover(
                movie_item, on_status=lambda m: print(m)
            )
        else:
            _, _, winning_url, fresh_streams = _extract_from_single_provider(
                provider,
                chosen.url,
                config=config,
                use_fzf=not args.no_fzf,
                debug=debug,
            )

        if fresh_streams:
            stream = pick_best_stream(
                fresh_streams,
                args.quality or chosen.quality or config.quality,
                interactive=args.quality is None and len(fresh_streams) > 1,
                fzf_path=config.fzf_path,
                use_fzf=not args.no_fzf,
            )
    except Exception as exc:
        debug.log("HISTORY", f"Ekstraksi ulang gagal ({exc}), memakai URL stream tersimpan.")

    if stream is None and chosen.stream_url:
        subs = [SubtitleTrack(url=chosen.subtitle_url)] if chosen.subtitle_url else []
        stream = StreamSource(
            url=chosen.stream_url,
            quality=chosen.quality or "auto",
            server_name=chosen.server_name,
            stream_type="mp4" if ".mp4" in chosen.stream_url.lower() else "hls",
            referer=chosen.referer,
            user_agent=chosen.user_agent or config.user_agent,
            headers=dict(chosen.headers),
            subtitles=subs,
        )

    if stream is None:
        print("Tidak dapat memutar ulang film ini (stream gagal diekstrak).")
        return 1

    return _run_playback_or_download(
        stream=stream,
        title=chosen.title,
        movie_url=winning_url,
        year=chosen.year,
        provider_name=winning_provider,
        config=config,
        history=history,
        download=args.download,
        output_dir=Path(args.output_dir).expanduser() if args.output_dir else None,
        start_seconds=chosen.position_seconds,
        debug=debug,
    )


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="film-cli",
        description="Cari dan tonton film (Indonesia & luar sub-Indo) langsung dari terminal via mpv & fzf.",
    )
    parser.add_argument(
        "query",
        nargs="*",
        help="Judul film yang ingin dicari (kosongkan untuk input interaktif).",
    )
    parser.add_argument(
        "-g",
        "--genre",
        help="Filter film berdasarkan genre (contoh: action, horror, comedy, drama, romance, sci-fi, thriller, animation).",
    )
    parser.add_argument(
        "--page",
        type=int,
        default=1,
        help="Nomor halaman hasil pencarian / genre / katalog (default: 1).",
    )
    parser.add_argument(
        "-q",
        "--quality",
        help="Preferensi kualitas stream (contoh: 1080p, 720p, 480p, best).",
    )
    parser.add_argument(
        "--sub-pick",
        action="store_true",
        help="Tampilkan menu pemilih subtitle sebelum memutar di mode CLI.",
    )
    parser.add_argument(
        "--no-sub",
        action="store_true",
        help="Putar film tanpa memuat subtitle eksternal.",
    )
    parser.add_argument(
        "--no-poster",
        action="store_true",
        help="Nonaktifkan preview poster di mode TUI.",
    )
    parser.add_argument(
        "-d",
        "--download",
        action="store_true",
        help="Unduh film via yt-dlp/ffmpeg alih-alih memutarnya di mpv.",
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        help="Folder tujuan unduhan saat memakai -d/--download.",
    )
    parser.add_argument(
        "--history",
        action="store_true",
        help="Tampilkan riwayat tontonan dan lanjutkan menonton dari posisi terakhir.",
    )
    parser.add_argument(
        "--clear-history",
        action="store_true",
        help="Hapus seluruh riwayat tontonan lokal.",
    )
    parser.add_argument(
        "--url",
        help="Buka langsung URL halaman film atau URL embed tanpa proses pencarian.",
    )
    parser.add_argument(
        "--mirror",
        help="Override domain mirror aktif (contoh: https://mirror-baru.example).",
    )
    parser.add_argument(
        "-p",
        "--provider",
        choices=AVAILABLE_PROVIDERS,
        help=f"Pilih provider ({', '.join(AVAILABLE_PROVIDERS)}). Default: auto (multi-provider + failover).",
    )
    parser.add_argument(
        "--sync-mirrors",
        action="store_true",
        help="Paksa sinkronisasi ulang daftar domain mirror terbaru dari registry online.",
    )
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help="Lewati pengecekan cepat stream aktif (HTTP 200/206) sebelum pemutaran.",
    )
    parser.add_argument(
        "--config",
        help="Path ke file config.json kustom.",
    )
    parser.add_argument(
        "--playwright",
        action="store_true",
        help="Aktifkan fallback Playwright untuk intercept .m3u8 pada embed ber-JS berat.",
    )
    parser.add_argument(
        "--tui",
        action="store_true",
        help="Buka antarmuka TUI layar penuh (default otomatis saat dijalankan tanpa argumen).",
    )
    parser.add_argument(
        "--cli",
        action="store_true",
        help="Paksa mode CLI klasik (fzf / menu angka) tanpa membuka TUI.",
    )
    parser.add_argument(
        "--no-fzf",
        action="store_true",
        help="Paksa gunakan menu angka bawaan tanpa fzf.",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Cetak detail request HTTP, status code, daftar iframe, dan link .m3u8 hasil ekstraksi.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    config = load_config(args.config)
    debug = DebugLogger(enabled=args.debug)
    history = HistoryStore(config.resolved_history_path)

    if args.clear_history:
        history.clear()
        print("Riwayat tontonan berhasil dihapus.")
        return 0

    if args.history:
        return _handle_history_flow(args, config, history, debug)

    # Jalankan TUI penuh jika diminta (--tui) atau dipanggil tanpa argumen di terminal interaktif
    launch_tui = args.tui or (
        not args.cli
        and not args.query
        and not args.genre
        and not args.url
        and not args.download
        and sys.stdin.isatty()
        and sys.stdout.isatty()
    )
    if launch_tui:
        try:
            from tui import run_tui

            return run_tui(
                config,
                provider_name=args.provider,
                mirror_override=args.mirror,
                use_playwright=True if args.playwright else None,
                sync_mirrors=args.sync_mirrors,
                verify_streams=False if args.no_verify else None,
                initial_query=" ".join(args.query).strip(),
                initial_genre=(args.genre or "").strip(),
                initial_quality=args.quality,
                initial_page=max(1, args.page),
                enable_poster=not args.no_poster,
                debug=args.debug,
            )
        except ImportError:
            if args.tui:
                print(
                    "Paket 'textual' belum terpasang untuk mode TUI.\n"
                    "Jalankan: pip install textual",
                    file=sys.stderr,
                )
                return 1
            debug.log("INIT", "textual tidak tersedia, fallback ke mode CLI klasik.")

    provider = create_provider(
        config,
        provider_name=args.provider,
        mirror_override=args.mirror,
        use_playwright=True if args.playwright else None,
        sync_mirrors=args.sync_mirrors,
        verify_streams=False if args.no_verify else None,
        debug=args.debug,
    )
    debug.log("INIT", f"Provider={provider.name} | HTTP={provider.http.backend}")

    chosen_movie: MovieItem | None = None
    if args.url:
        chosen_movie = MovieItem(title="", url=args.url, provider=args.provider or "")
    elif args.genre and not args.query:
        genre_q = args.genre.strip()
        page_num = max(1, args.page)
        print(f"Memuat film genre '{genre_q}' (Hal. {page_num})...")
        try:
            results = provider.get_by_genre(genre_q, page=page_num)
        except Exception as exc:
            print(f"Gagal memuat genre '{genre_q}': {exc}", file=sys.stderr)
            return 1
        if not results:
            print(f"Tidak ditemukan film untuk genre '{genre_q}' (Hal. {page_num}).")
            return 1
        is_multi = isinstance(provider, AutoProvider)
        chosen_movie = select_item(
            results,
            label_fn=lambda m: m.display_label(show_provider=is_multi),
            prompt=f"Genre {genre_q} >",
            header=f"Film Genre {genre_q.title()} — Hal. {page_num} ({len(results)} hasil)",
            fzf_path=config.fzf_path,
            use_fzf=not args.no_fzf,
        )
        if not chosen_movie:
            return 0
    else:
        query = " ".join(args.query).strip()
        if not query:
            try:
                query = input("Cari judul film: ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                return 0
        if not query:
            print("Judul pencarian tidak boleh kosong.")
            return 1

        page_num = max(1, args.page)
        if isinstance(provider, AutoProvider):
            print(f"Mencari '{query}' (Hal. {page_num}) di {len(provider.providers)} provider secara paralel...")
        else:
            print(f"Mencari '{query}' (Hal. {page_num}) di [{provider.name}]...")

        try:
            try:
                results = provider.search(query, page=page_num)  # type: ignore[call-arg]
            except TypeError:
                results = provider.search(query)
        except Exception as exc:
            print(f"Gagal mencari film: {exc}", file=sys.stderr)
            return 1

        if not results:
            print(f"Tidak ditemukan hasil untuk '{query}'.")
            print("Tip: jalankan dengan --debug atau --sync-mirrors untuk memeriksa status provider.")
            return 1

        is_multi = isinstance(provider, AutoProvider)
        chosen_movie = select_item(
            results,
            label_fn=lambda m: m.display_label(show_provider=is_multi),
            prompt="Pilih film >",
            header=f"Hasil pencarian: {query} ({len(results)} hasil)",
            fzf_path=config.fzf_path,
            use_fzf=not args.no_fzf,
        )
        if not chosen_movie:
            return 0

    try:
        if isinstance(provider, AutoProvider):
            (
                title,
                year,
                winning_provider,
                winning_url,
                streams,
            ) = _extract_auto_with_episodes_and_failover(
                provider,
                chosen_movie,
                config=config,
                use_fzf=not args.no_fzf,
                debug=debug,
            )
        else:
            title, year, winning_url, streams = _extract_from_single_provider(
                provider,
                chosen_movie.url,
                config=config,
                use_fzf=not args.no_fzf,
                debug=debug,
            )
            winning_provider = provider.name
    except Exception as exc:
        print(f"Gagal mengambil detail/stream: {exc}", file=sys.stderr)
        return 1

    title = chosen_movie.title or title or winning_url
    year = chosen_movie.year or year

    if not streams:
        print(
            "Tidak ada URL stream (.m3u8/.mp4) aktif yang berhasil diekstrak.\n"
            "Tip: coba jalankan ulang dengan --debug, --sync-mirrors, atau --playwright."
        )
        return 1

    chosen_stream = pick_best_stream(
        streams,
        args.quality or config.quality,
        interactive=(args.quality is None and len(streams) > 1),
        fzf_path=config.fzf_path,
        use_fzf=not args.no_fzf,
    )
    if not chosen_stream:
        return 0

    if args.no_sub:
        chosen_stream = replace(chosen_stream, subtitles=[])
    elif args.sub_pick and chosen_stream.subtitles:
        none_track = SubtitleTrack(url="", language="none", label="Tanpa Subtitle")
        sub_options = list(chosen_stream.subtitles) + [none_track]
        picked_sub = select_item(
            sub_options,
            label_fn=lambda s: f"{s.label} [{s.language}]" if s.url else s.label,
            prompt="Pilih Subtitle >",
            header=f"Subtitle untuk {title} ({len(chosen_stream.subtitles)} tersedia)",
            fzf_path=config.fzf_path,
            use_fzf=not args.no_fzf,
        )
        if picked_sub is not None:
            if not picked_sub.url:
                chosen_stream = replace(chosen_stream, subtitles=[])
            else:
                others = [s for s in chosen_stream.subtitles if s.url != picked_sub.url]
                chosen_stream = replace(chosen_stream, subtitles=[picked_sub] + others)

    prev_entry = history.get(winning_url)
    start_seconds = 0.0
    if prev_entry and prev_entry.position_seconds >= 10 and not args.download:
        ts = format_timestamp(prev_entry.position_seconds)
        try:
            ans = input(f"Lanjutkan dari posisi terakhir ({ts})? [Y/n]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            ans = "n"
        if ans in ("", "y", "ya", "yes"):
            start_seconds = prev_entry.position_seconds

    return _run_playback_or_download(
        stream=chosen_stream,
        title=title,
        movie_url=winning_url,
        year=year,
        provider_name=winning_provider,
        config=config,
        history=history,
        download=args.download,
        output_dir=Path(args.output_dir).expanduser() if args.output_dir else None,
        start_seconds=start_seconds,
        debug=debug,
    )


def main_tui(argv: list[str] | None = None) -> int:
    """Entry point shortcut untuk perintah `film-tui`."""
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if "--tui" not in raw_args:
        raw_args = ["--tui"] + raw_args
    return main(raw_args)


if __name__ == "__main__":
    raise SystemExit(main())
