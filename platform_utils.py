"""Deteksi OS & path default lintas platform (Linux, Windows, macOS, Android Termux)."""

from __future__ import annotations

import os
import platform
import shutil
import sys
from pathlib import Path


def detect_platform() -> str:
    """Mengembalikan salah satu dari: 'android_termux', 'windows', 'macos', 'linux'."""
    if (
        os.environ.get("TERMUX_VERSION")
        or os.environ.get("PREFIX", "").startswith("/data/data/com.termux")
        or Path("/data/data/com.termux").exists()
    ):
        return "android_termux"

    if sys.platform.startswith("win") or platform.system().lower() == "windows":
        return "windows"

    if sys.platform == "darwin" or platform.system().lower() == "darwin":
        return "macos"

    return "linux"


def platform_label(plat: str | None = None) -> str:
    p = plat or detect_platform()
    return {
        "android_termux": "Android (Termux)",
        "windows": "Windows",
        "macos": "macOS",
        "linux": "Linux",
    }.get(p, p)


def default_data_dir(plat: str | None = None) -> Path:
    p = plat or detect_platform()
    if p == "windows":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            return Path(base) / "film-cli"
        return Path.home() / "AppData" / "Local" / "film-cli"
    return Path.home() / ".local" / "share" / "film-cli"


def default_download_dir(plat: str | None = None) -> Path:
    p = plat or detect_platform()
    if p == "android_termux":
        shared_movies = Path.home() / "storage" / "movies"
        if shared_movies.exists():
            return shared_movies / "film-cli"
    return Path.home() / "Videos" / "film-cli"


def find_executable(name_or_path: str, extra_candidates: tuple[str, ...] = ()) -> str | None:
    """Mencari binary di PATH atau lokasi instalasi umum (termasuk Windows)."""
    if not name_or_path:
        return None
    found = shutil.which(name_or_path)
    if found:
        return found
    p = Path(name_or_path).expanduser()
    if p.exists():
        return str(p)

    for candidate in extra_candidates:
        cpath = Path(os.path.expandvars(candidate)).expanduser()
        if cpath.exists():
            return str(cpath)
        which_c = shutil.which(candidate)
        if which_c:
            return which_c

    return None


def find_mpv_binary(configured_path: str = "mpv", plat: str | None = None) -> str | None:
    p = plat or detect_platform()
    extras: tuple[str, ...] = ()
    if p == "windows":
        extras = (
            "mpv.exe",
            r"%LOCALAPPDATA%\Programs\mpv\mpv.exe",
            r"%USERPROFILE%\scoop\shims\mpv.exe",
            r"C:\Program Files\mpv\mpv.exe",
            r"C:\ProgramData\chocolatey\bin\mpv.exe",
        )
    elif p == "macos":
        extras = ("/opt/homebrew/bin/mpv", "/usr/local/bin/mpv")
    return find_executable(configured_path, extras)


def find_vlc_binary(plat: str | None = None) -> str | None:
    p = plat or detect_platform()
    extras: tuple[str, ...] = ("vlc",)
    if p == "windows":
        extras = (
            "vlc.exe",
            r"C:\Program Files\VideoLAN\VLC\vlc.exe",
            r"C:\Program Files (x86)\VideoLAN\VLC\vlc.exe",
        )
    elif p == "macos":
        extras = ("/Applications/VLC.app/Contents/MacOS/VLC",)
    return find_executable("vlc", extras)
