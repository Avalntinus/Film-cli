"""Renderer poster film ke TrueColor ANSI half-block untuk TUI terminal (tanpa dependensi baru)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections import OrderedDict

from providers.base import DebugLogger, HttpClient

# Hapus semua escape sequence non-SGR (mis. \x1b[?25l hide cursor dari chafa)
_NON_SGR_ESC_RE = re.compile(r"\x1b\[[0-9;?]*[A-LN-Za-ln-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


def _detached_kwargs() -> dict[str, object]:
    """Lepas proses anak dari /dev/tty agar tidak pernah mengirim query terminal ke TUI."""
    return {"start_new_session": True} if os.name == "posix" else {}


class PosterRenderer:
    """Mengunduh dan merender poster ke TrueColor ANSI (chafa -> Pillow -> ffmpeg)."""

    def __init__(
        self,
        http: HttpClient,
        *,
        max_cache: int = 32,
        debug: DebugLogger | None = None,
    ) -> None:
        self.http = http
        self.max_cache = max_cache
        self.debug = debug or http.debug
        self._cache: OrderedDict[tuple[str, int, int], str] = OrderedDict()

    @staticmethod
    def rgb_bytes_to_halfblock_ansi(rgb_bytes: bytes, width: int, pixel_height: int) -> str:
        """Mengubah buffer raw RGB24 (width x pixel_height) menjadi Unicode half-block TrueColor."""
        expected = width * pixel_height * 3
        if len(rgb_bytes) < expected or width <= 0 or pixel_height <= 0:
            return ""

        lines: list[str] = []
        row_stride = width * 3
        for y in range(0, pixel_height - (pixel_height % 2), 2):
            top_off = y * row_stride
            bot_off = (y + 1) * row_stride
            parts: list[str] = []
            for x in range(width):
                t = top_off + x * 3
                b = bot_off + x * 3
                r1, g1, b1 = rgb_bytes[t], rgb_bytes[t + 1], rgb_bytes[t + 2]
                r2, g2, b2 = rgb_bytes[b], rgb_bytes[b + 1], rgb_bytes[b + 2]
                parts.append(f"\x1b[38;2;{r1};{g1};{b1};48;2;{r2};{g2};{b2}m▀")
            parts.append("\x1b[0m")
            lines.append("".join(parts))
        return "\n".join(lines)

    @classmethod
    def render_bytes(cls, image_bytes: bytes, *, width: int = 20, height: int = 12) -> str:
        """Merender byte gambar (JPEG/PNG/WebP) ke string ANSI TrueColor."""
        if not image_bytes or width <= 0 or height <= 0:
            return ""

        # 1. Prioritas: chafa (WAJIB --probe=off + lepas /dev/tty agar tidak bocor ke stdin TUI)
        chafa_bin = shutil.which("chafa")
        if chafa_bin:
            try:
                proc = subprocess.run(
                    [
                        chafa_bin,
                        "--probe=off",
                        "--format",
                        "symbols",
                        "--symbols",
                        "half",
                        "--colors",
                        "full",
                        "--bg",
                        "#0b0e14",
                        "--animate",
                        "off",
                        "--size",
                        f"{width}x{height}",
                        "-",
                    ],
                    input=image_bytes,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    check=False,
                    **_detached_kwargs(),
                )
                if proc.returncode == 0 and proc.stdout:
                    raw_ansi = proc.stdout.decode("utf-8", errors="replace").rstrip("\n")
                    return _NON_SGR_ESC_RE.sub("", raw_ansi)
            except Exception:
                pass

        # 2. Fallback: Pillow (jika terpasang di environment pengguna)
        try:
            import io
            from PIL import Image  # type: ignore

            img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
            img = img.resize((width, height * 2))
            return cls.rgb_bytes_to_halfblock_ansi(img.tobytes(), width, height * 2)
        except Exception:
            pass

        # 3. Fallback: ffmpeg (decode ke RGB24 raw lalu render half-block murni Python)
        ffmpeg_bin = shutil.which("ffmpeg")
        if ffmpeg_bin:
            try:
                px_h = height * 2
                proc = subprocess.run(
                    [
                        ffmpeg_bin,
                        "-loglevel",
                        "error",
                        "-i",
                        "pipe:0",
                        "-vf",
                        f"scale={width}:{px_h}:flags=lanczos",
                        "-frames:v",
                        "1",
                        "-f",
                        "rawvideo",
                        "-pix_fmt",
                        "rgb24",
                        "pipe:1",
                    ],
                    input=image_bytes,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    timeout=6,
                    check=False,
                    **_detached_kwargs(),
                )
                if proc.returncode == 0 and proc.stdout:
                    return cls.rgb_bytes_to_halfblock_ansi(proc.stdout, width, px_h)
            except Exception:
                pass

        return ""

    def _download_bytes(self, url: str) -> bytes:
        try:
            if self.http._session is not None:
                resp = self.http._session.get(
                    url,
                    headers={"User-Agent": self.http.user_agent},
                    timeout=8,
                    allow_redirects=True,
                )
                if int(resp.status_code) < 400 and resp.content:
                    return bytes(resp.content)
                return b""

            import urllib.request

            req = urllib.request.Request(url, headers={"User-Agent": self.http.user_agent})
            with urllib.request.urlopen(req, timeout=8) as resp:
                return resp.read()
        except Exception as exc:
            self.debug.log("POSTER", f"Gagal mengunduh poster ({url[:60]}): {exc}")
            return b""

    def render_url(self, url: str, *, width: int = 20, height: int = 12) -> str:
        """Mengunduh poster dari URL dan mengembalikan string ANSI dengan LRU cache."""
        if not url or not url.startswith("http"):
            return ""
        key = (url, width, height)
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]

        raw = self._download_bytes(url)
        rendered = self.render_bytes(raw, width=width, height=height) if raw else ""
        self._cache[key] = rendered
        if len(self._cache) > self.max_cache:
            self._cache.popitem(last=False)
        return rendered
