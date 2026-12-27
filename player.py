"""Pemutar video lintas platform (Linux/macOS/Windows mpv & VLC + Android Termux Intent) & downloader."""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from config_loader import AppConfig
from platform_utils import detect_platform, find_mpv_binary, find_vlc_binary
from providers.base import DebugLogger, StreamSource


@dataclass
class PlaybackResult:
    returncode: int
    position_seconds: float = 0.0
    duration_seconds: float = 0.0
    command: list[str] | None = None
    backend: str = "mpv"


def _sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", name).strip()
    return cleaned[:120] or "film"


def build_mpv_command(
    stream: StreamSource,
    config: AppConfig,
    *,
    title: str = "",
    start_seconds: float = 0.0,
    ipc_socket_path: str | None = None,
    mpv_binary: str | None = None,
) -> list[str]:
    """Menyusun argumen CLI untuk menjalankan mpv dengan header & subtitle yang tepat."""
    cmd: list[str] = [mpv_binary or config.mpv_path]

    user_agent = stream.user_agent or config.user_agent
    if stream.referer:
        cmd.append(f"--referrer={stream.referer}")
    if user_agent:
        cmd.append(f"--user-agent={user_agent}")

    extra_fields: list[str] = []
    for key, val in stream.headers.items():
        if not val:
            continue
        if key.lower() in ("referer", "user-agent"):
            continue
        safe_val = val.replace(",", "\\,")
        extra_fields.append(f"{key}: {safe_val}")

    if extra_fields:
        cmd.append(f"--http-header-fields={','.join(extra_fields)}")

    for sub in stream.subtitles:
        if sub.url:
            cmd.append(f"--sub-file={sub.url}")

    if title:
        cmd.append(f"--force-media-title={title}")

    if start_seconds and start_seconds >= 5:
        cmd.append(f"--start={int(start_seconds)}")

    if ipc_socket_path:
        cmd.append(f"--input-ipc-server={ipc_socket_path}")

    # Optimasi stabilitas HLS (cegah TLS keep-alive EOF & dukung segmen non-.ts seperti .jpg/.txt)
    if stream.stream_type == "hls":
        if ".m3u8" not in stream.url.lower():
            cmd.append("--demuxer-lavf-format=hls")
        cmd.append("--demuxer-lavf-o=allowed_extensions=ALL,http_persistent=0,http_multiple=0")
        cmd.append("--stream-lavf-o=reconnect=1,reconnect_streamed=1,reconnect_delay_max=3")
        cmd.append("--network-timeout=15")

    cmd.extend(config.mpv_extra_args)
    cmd.append(stream.url)
    return cmd


def build_vlc_command(
    stream: StreamSource,
    config: AppConfig,
    *,
    title: str = "",
    start_seconds: float = 0.0,
    vlc_binary: str = "vlc",
) -> list[str]:
    """Menyusun argumen CLI untuk pemutar cadangan VLC (Windows/Linux/macOS)."""
    cmd: list[str] = [vlc_binary]
    user_agent = stream.user_agent or config.user_agent
    if stream.referer:
        cmd.append(f"--http-referrer={stream.referer}")
    if user_agent:
        cmd.append(f"--http-user-agent={user_agent}")
    if title:
        cmd.append(f"--meta-title={title}")
    if start_seconds and start_seconds >= 5:
        cmd.append(f"--start-time={int(start_seconds)}")
    if stream.subtitles and stream.subtitles[0].url:
        cmd.append(f"--sub-file={stream.subtitles[0].url}")
    cmd.append(stream.url)
    return cmd


def build_termux_intent_command(
    stream: StreamSource,
    *,
    title: str = "",
    target: str = "mpv",
) -> list[str]:
    """Menyusun perintah `am start` untuk memutar stream di mpv-android atau VLC Android (Termux)."""
    cmd = [
        "am",
        "start",
        "--user",
        "0",
        "-a",
        "android.intent.action.VIEW",
        "-d",
        stream.url,
        "-t",
        "video/*",
    ]
    if target == "mpv":
        cmd.extend(["-n", "is.xyz.mpv/.MPVActivity"])
        if title:
            cmd.extend(["--es", "title", title])
        if stream.subtitles and stream.subtitles[0].url:
            cmd.extend(["--esa", "subs", stream.subtitles[0].url])
            cmd.extend(["--es", "subs.enable", stream.subtitles[0].url])
    elif target == "vlc":
        cmd.extend(["-n", "org.videolan.vlc/org.videolan.vlc.gui.video.VideoPlayerActivity"])
        if title:
            cmd.extend(["--es", "title", title])
        if stream.subtitles and stream.subtitles[0].url:
            cmd.extend(["--es", "subtitles_location", stream.subtitles[0].url])
    return cmd


def _query_mpv_property(sock_path: str, prop: str) -> float | None:
    if not os.path.exists(sock_path):
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.5)
            sock.connect(sock_path)
            payload = (json.dumps({"command": ["get_property", prop]}) + "\n").encode("utf-8")
            sock.sendall(payload)
            raw = sock.recv(4096).decode("utf-8", errors="ignore")
            for line in raw.splitlines():
                try:
                    msg = json.loads(line)
                    if msg.get("error") == "success" and isinstance(
                        msg.get("data"), (int, float)
                    ):
                        return float(msg["data"])
                except json.JSONDecodeError:
                    continue
    except OSError:
        return None
    return None


def _run_mpv(
    stream: StreamSource,
    config: AppConfig,
    *,
    mpv_bin: str,
    title: str,
    start_seconds: float,
    track_position: bool,
    plat: str,
    logger: DebugLogger,
) -> PlaybackResult:
    use_ipc = track_position and plat != "windows" and hasattr(socket, "AF_UNIX")
    ipc_dir: tempfile.TemporaryDirectory[str] | None = None
    ipc_socket_path: str | None = None
    if use_ipc:
        ipc_dir = tempfile.TemporaryDirectory(prefix="film-cli-mpv-")
        ipc_socket_path = str(Path(ipc_dir.name) / "mpv.sock")

    cmd = build_mpv_command(
        stream,
        config,
        title=title,
        start_seconds=start_seconds,
        ipc_socket_path=ipc_socket_path,
        mpv_binary=mpv_bin,
    )
    logger.log("MPV", "Menjalankan perintah: " + " ".join(cmd))

    last_pos = start_seconds
    last_dur = 0.0
    stop_event = threading.Event()

    def poll_ipc() -> None:
        nonlocal last_pos, last_dur
        if not ipc_socket_path:
            return
        while not stop_event.is_set():
            pos = _query_mpv_property(ipc_socket_path, "time-pos")
            if pos is not None and pos >= 0:
                last_pos = pos
            dur = _query_mpv_property(ipc_socket_path, "duration")
            if dur is not None and dur > 0:
                last_dur = dur
            stop_event.wait(1.5)

    try:
        proc = subprocess.Popen(cmd)
        poller: threading.Thread | None = None
        if ipc_socket_path:
            poller = threading.Thread(target=poll_ipc, daemon=True)
            poller.start()

        returncode = proc.wait()
        stop_event.set()
        if poller:
            poller.join(timeout=1.0)

        return PlaybackResult(
            returncode=returncode,
            position_seconds=round(last_pos, 1),
            duration_seconds=round(last_dur, 1),
            command=cmd,
            backend="mpv",
        )
    finally:
        stop_event.set()
        if ipc_dir is not None:
            ipc_dir.cleanup()


def play_stream(
    stream: StreamSource,
    config: AppConfig,
    *,
    title: str = "",
    start_seconds: float = 0.0,
    track_position: bool = True,
    debug: DebugLogger | None = None,
    platform_override: str | None = None,
) -> PlaybackResult:
    """Memutar stream di pemutar sesuai OS (mpv/VLC di Desktop, mpv-android/VLC di Termux)."""
    logger = debug or DebugLogger(False)
    plat = platform_override or detect_platform()
    backend = (config.player_backend or "auto").lower()

    # 1. Android Termux mode (prioritas mpv-android -> VLC Android -> chooser)
    if backend in ("termux_mpv", "termux_vlc") or (backend == "auto" and plat == "android_termux"):
        am_bin = shutil.which("am")
        if am_bin:
            targets = ["vlc"] if backend == "termux_vlc" else ["mpv", "vlc", "chooser"]
            for tgt in targets:
                cmd = build_termux_intent_command(stream, title=title, target=tgt)
                logger.log("TERMUX", f"Membuka player Android ({tgt}): {' '.join(cmd)}")
                proc = subprocess.run(cmd, check=False)
                if proc.returncode == 0:
                    return PlaybackResult(
                        returncode=0,
                        position_seconds=start_seconds,
                        command=cmd,
                        backend=f"termux_{tgt}",
                    )
        # Jika `am` tidak ada, lanjut coba mpv lokal (mis. Termux X11)

    # 2. Desktop / POSIX mpv
    if backend in ("auto", "mpv"):
        mpv_bin = find_mpv_binary(config.mpv_path, plat=plat)
        if mpv_bin:
            return _run_mpv(
                stream,
                config,
                mpv_bin=mpv_bin,
                title=title,
                start_seconds=start_seconds,
                track_position=track_position,
                plat=plat,
                logger=logger,
            )

    # 3. Fallback VLC
    if backend in ("auto", "vlc"):
        vlc_bin = find_vlc_binary(plat=plat)
        if vlc_bin:
            cmd = build_vlc_command(
                stream,
                config,
                title=title,
                start_seconds=start_seconds,
                vlc_binary=vlc_bin,
            )
            logger.log("VLC", "Menjalankan perintah: " + " ".join(cmd))
            proc = subprocess.run(cmd, check=False)
            return PlaybackResult(
                returncode=proc.returncode,
                position_seconds=start_seconds,
                command=cmd,
                backend="vlc",
            )

    if plat == "android_termux":
        raise FileNotFoundError(
            "Player tidak ditemukan di Termux. Pasang aplikasi 'mpv-android' atau 'VLC' di Android."
        )
    if plat == "windows":
        raise FileNotFoundError(
            "mpv.exe / vlc.exe tidak ditemukan. Pasang mpv (mis. `winget install mpv` atau `scoop install mpv`)."
        )
    raise FileNotFoundError(
        f"Binary mpv tidak ditemukan ('{config.mpv_path}'). "
        "Pasang mpv (Fedora: `sudo dnf install mpv`, Arch: `sudo pacman -S mpv`)."
    )


def build_download_command(
    stream: StreamSource,
    config: AppConfig,
    *,
    title: str,
    output_dir: Path | None = None,
    prefer_tool: str = "auto",
) -> tuple[str, list[str], Path]:
    """Menyusun perintah download via yt-dlp (utama) atau ffmpeg (fallback)."""
    target_dir = output_dir or config.resolved_download_dir
    safe_name = _sanitize_filename(title)
    user_agent = stream.user_agent or config.user_agent

    has_yt_dlp = bool(shutil.which(config.yt_dlp_path))
    has_ffmpeg = bool(shutil.which(config.ffmpeg_path))

    use_yt_dlp = (prefer_tool == "yt-dlp") or (prefer_tool == "auto" and has_yt_dlp)
    if use_yt_dlp:
        out_template = target_dir / f"{safe_name}.%(ext)s"
        cmd = [
            config.yt_dlp_path,
            "--no-part",
            "-o",
            str(out_template),
        ]
        if stream.referer:
            cmd.extend(["--referer", stream.referer])
        if user_agent:
            cmd.extend(["--user-agent", user_agent])
        for key, val in stream.headers.items():
            if val and key.lower() not in ("referer", "user-agent"):
                cmd.extend(["--add-header", f"{key}:{val}"])
        cmd.append(stream.url)
        return "yt-dlp", cmd, target_dir / f"{safe_name}.mp4"

    if prefer_tool == "ffmpeg" or (prefer_tool == "auto" and has_ffmpeg):
        out_file = target_dir / f"{safe_name}.mp4"
        header_lines: list[str] = []
        if stream.referer:
            header_lines.append(f"Referer: {stream.referer}")
        if user_agent:
            header_lines.append(f"User-Agent: {user_agent}")
        for key, val in stream.headers.items():
            if val and key.lower() not in ("referer", "user-agent"):
                header_lines.append(f"{key}: {val}")

        cmd = [config.ffmpeg_path, "-y"]
        if header_lines:
            cmd.extend(["-headers", "\r\n".join(header_lines) + "\r\n"])
        cmd.extend(["-i", stream.url, "-c", "copy"])
        if stream.stream_type == "hls":
            cmd.extend(["-bsf:a", "aac_adtstoasc"])
        cmd.append(str(out_file))
        return "ffmpeg", cmd, out_file

    raise FileNotFoundError(
        "Baik 'yt-dlp' maupun 'ffmpeg' tidak ditemukan. "
        "Pasang salah satunya untuk menggunakan fitur -d/--download."
    )


def _download_subtitle_file(
    sub_url: str,
    dest_stem: Path,
    *,
    referer: str = "",
    user_agent: str = "",
    debug: DebugLogger | None = None,
) -> Path | None:
    ext = ".vtt" if ".vtt" in sub_url.lower() else ".srt"
    dest = dest_stem.with_suffix(f".id{ext}")
    headers = {}
    if user_agent:
        headers["User-Agent"] = user_agent
    if referer:
        headers["Referer"] = referer
    try:
        req = urllib.request.Request(sub_url, headers=headers)
        with urllib.request.urlopen(req, timeout=15) as resp:
            dest.write_bytes(resp.read())
        if debug:
            debug.log("DOWNLOAD", f"Subtitle tersimpan: {dest}")
        return dest
    except Exception as exc:
        if debug:
            debug.log("DOWNLOAD", f"Gagal mengunduh subtitle ({sub_url}): {exc}")
        return None


def download_stream(
    stream: StreamSource,
    config: AppConfig,
    *,
    title: str,
    output_dir: Path | None = None,
    debug: DebugLogger | None = None,
) -> int:
    """Mengunduh stream video (dan subtitle Indonesia jika tersedia)."""
    logger = debug or DebugLogger(False)
    target_dir = output_dir or config.resolved_download_dir
    target_dir.mkdir(parents=True, exist_ok=True)

    tool, cmd, expected_file = build_download_command(
        stream, config, title=title, output_dir=target_dir
    )
    logger.log("DOWNLOAD", f"Menggunakan {tool}: {' '.join(cmd)}")
    print(f"Mengunduh ke {target_dir} menggunakan {tool}...")

    if stream.subtitles:
        _download_subtitle_file(
            stream.subtitles[0].url,
            expected_file.with_suffix(""),
            referer=stream.referer,
            user_agent=stream.user_agent or config.user_agent,
            debug=logger,
        )

    result = subprocess.run(cmd, check=False)
    return result.returncode
