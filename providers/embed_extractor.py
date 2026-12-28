"""Ekstraktor halaman embed/iframe player (Vidara, Abyss/HydraX, JS unpacker, HLS, Playwright)."""

from __future__ import annotations

import base64
import html
import json
import re
from urllib.parse import urljoin, urlparse

from providers.base import DebugLogger, HttpClient, StreamSource, SubtitleTrack

# Karakter base-62 standar untuk Dean Edwards packer
_BASE62_ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"

# Pola packed JS: eval(function(p,a,c,k,e,d){...}('payload',a,c,'symtab'.split('|'),...))
_PACKED_JS_RE = re.compile(
    r"eval\s*\(\s*function\s*\(\s*p\s*,\s*a\s*,\s*c\s*,\s*k\s*,\s*e\s*,\s*[dr]\s*\)"
    r".*?\}\s*\(\s*(?P<q1>['\"])(?P<payload>(?:\\.|(?!(?P=q1)).)*)(?P=q1)\s*,\s*"
    r"(?P<radix>\d+)\s*,\s*(?P<count>\d+)\s*,\s*"
    r"(?P<q2>['\"])(?P<symtab>(?:\\.|(?!(?P=q2)).)*)(?P=q2)\s*\.split\s*\(\s*['\"]\|['\"]\s*\)",
    re.DOTALL,
)

# Pola umum stream di variabel JS / JWPlayer / Clappr / VideoJS / JSON
_LABELED_SOURCE_RE = re.compile(
    r"""(?:\{[^\{\}]{0,300}?)"""
    r"""(?:file|src|source|url|hlsUrl|streaming_url)\s*[:=]\s*['"](?P<url>(?:https?:)?//[^'"\s\\]+\.(?:m3u8|mp4)[^'"\s\\]*)['"]"""
    r"""(?:[^\{\}]{0,200}?(?:label|res|quality|size)\s*[:=]\s*['"]?(?P<quality>\d{3,4}p?|HD|FHD|SD|Auto)['"]?)?""",
    re.IGNORECASE,
)

_REVERSE_LABELED_SOURCE_RE = re.compile(
    r"""(?:label|res|quality|size)\s*[:=]\s*['"]?(?P<quality>\d{3,4}p?|HD|FHD|SD)['"]?"""
    r"""[^\{\}]{0,150}?(?:file|src|source|url)\s*[:=]\s*['"](?P<url>(?:https?:)?//[^'"\s\\]+\.(?:m3u8|mp4)[^'"\s\\]*)['"]""",
    re.IGNORECASE,
)

_GENERIC_STREAM_RE = re.compile(
    r"""(?P<url>https?://[^\s'"<>\\]+\.(?:m3u8|mp4)(?:\?[^\s'"<>\\]*)?)""",
    re.IGNORECASE,
)

_ATOB_RE = re.compile(r"""atob\(\s*['"]([A-Za-z0-9+/=]{16,})['"]\s*\)""")

_TRACK_TAG_RE = re.compile(r"<track\b([^>]+)>", re.IGNORECASE)
_ATTR_RE = re.compile(r"""(\w[\w-]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""")

_JS_TRACK_RE = re.compile(
    r"""\{[^\{\}]{0,250}?(?:file|src|url)\s*[:=]\s*['"](?P<url>(?:https?:)?//[^'"\s\\]+\.(?:vtt|srt|ass)(?:\?[^'"\s\\]*)?)['"]"""
    r"""[^\{\}]{0,200}?(?:label|lang|srclang|language)\s*[:=]\s*['"](?P<label>[^'"]+)['"]""",
    re.IGNORECASE,
)

_GENERIC_SUB_RE = re.compile(
    r"""(?P<url>https?://[^\s'"<>\\]+\.(?:vtt|srt|ass)(?:\?[^\s'"<>\\]*)?)""",
    re.IGNORECASE,
)

_IFRAME_SRC_RE = re.compile(
    r"""<iframe\b[^>]*?\b(?:src|data-src|data-litespeed-src)\s*=\s*['"](?P<url>[^'"]+)['"]""",
    re.IGNORECASE,
)

_QUALITY_HINT_RE = re.compile(r"(?:^|[^0-9])(2160|1440|1080|720|480|360|240)p?(?:[^0-9]|$)")

_IGNORED_URL_PATTERNS = (
    "doubleclick.net",
    "googlesyndication",
    "googletagmanager",
    "facebook.com/plugins",
    "disqus.com",
    "histats.com",
    "popads",
    "popcash",
    "blank.mp4",
    "ads.",
)


def _encode_base(num: int, radix: int) -> str:
    """Mengonversi angka desimal ke string berbasis radix (hingga base 62)."""
    if radix <= 1 or radix > len(_BASE62_ALPHABET):
        return str(num)
    if num == 0:
        return "0"
    chars: list[str] = []
    n = num
    while n > 0:
        n, rem = divmod(n, radix)
        chars.append(_BASE62_ALPHABET[rem])
    return "".join(reversed(chars))


def _unescape_js_string(value: str, quote_char: str) -> str:
    value = value.replace(f"\\{quote_char}", quote_char)
    value = value.replace("\\\\", "\\")
    return value


def unpack_dean_edwards(source: str, max_passes: int = 3) -> list[str]:
    """Membongkar blok JavaScript yang dipack dengan Dean Edwards Packer."""
    results: list[str] = []
    queue = [source]
    seen: set[str] = set()

    for _ in range(max_passes):
        next_queue: list[str] = []
        for chunk in queue:
            for match in _PACKED_JS_RE.finditer(chunk):
                payload = _unescape_js_string(match.group("payload"), match.group("q1"))
                symtab_raw = _unescape_js_string(match.group("symtab"), match.group("q2"))
                radix = int(match.group("radix"))
                count = int(match.group("count"))
                symtab = symtab_raw.split("|")

                lookup: dict[str, str] = {}
                for idx in range(min(count, len(symtab))):
                    token = _encode_base(idx, radix)
                    if symtab[idx]:
                        lookup[token] = symtab[idx]

                unpacked = re.sub(
                    r"\b[0-9A-Za-z]+\b",
                    lambda m: lookup.get(m.group(0), m.group(0)),
                    payload,
                )
                if unpacked and unpacked not in seen:
                    seen.add(unpacked)
                    results.append(unpacked)
                    next_queue.append(unpacked)
        if not next_queue:
            break
        queue = next_queue

    return results


def _normalize_text(text: str) -> str:
    cleaned = html.unescape(text)
    cleaned = cleaned.replace(r"\/", "/")
    cleaned = cleaned.replace(r"\u0026", "&").replace(r"\u002F", "/").replace(r"\u002f", "/")
    cleaned = cleaned.replace(r"\x2f", "/").replace(r"\x3a", ":")
    return cleaned


def _decode_atob_snippets(text: str) -> list[str]:
    decoded: list[str] = []
    for match in _ATOB_RE.finditer(text):
        raw_b64 = match.group(1)
        try:
            padded = raw_b64 + "=" * (-len(raw_b64) % 4)
            out = base64.b64decode(padded).decode("utf-8", errors="ignore")
            if "http" in out or ".m3u8" in out or ".mp4" in out or ".vtt" in out or ".srt" in out:
                decoded.append(out)
        except Exception:
            continue
    return decoded


def _is_ignored_url(url: str) -> bool:
    low = url.lower()
    return any(pat in low for pat in _IGNORED_URL_PATTERNS)


def _normalize_url(raw_url: str, base_url: str) -> str:
    url = html.unescape(raw_url).strip().strip("\"'")
    if not url:
        return ""
    if url.startswith("//"):
        parsed_base = urlparse(base_url)
        scheme = parsed_base.scheme or "https"
        return f"{scheme}:{url}"
    return urljoin(base_url, url)


def _infer_quality(url: str, explicit_quality: str = "") -> str:
    if explicit_quality:
        q = explicit_quality.strip()
        if q.isdigit():
            return f"{q}p"
        return q
    # Cek hanya path URL (bukan query token) agar angka acak di token tidak salah dibaca resolusi
    path = urlparse(url).path
    match = _QUALITY_HINT_RE.search(path)
    if match:
        return f"{match.group(1)}p"
    return "auto"


def _infer_stream_type(url: str) -> str:
    path = urlparse(url).path.lower()
    if path.endswith(".mp4") or ".mp4" in path:
        return "mp4"
    return "hls"


def _origin_from_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return ""


def sort_subtitles(
    subtitles: list[SubtitleTrack], preferred_langs: list[str] | None = None
) -> list[SubtitleTrack]:
    """Deduplikasi dan urutkan subtitle agar Bahasa Indonesia selalu di urutan atas."""
    prefs = [p.lower() for p in (preferred_langs or ["id", "ind", "indonesia", "indonesian"])]
    deduped: dict[str, SubtitleTrack] = {}
    for sub in subtitles:
        if sub.url and sub.url not in deduped:
            deduped[sub.url] = sub

    def score(track: SubtitleTrack) -> tuple[int, str]:
        hay = f"{track.language} {track.label} {track.url}".lower()
        for idx, pref in enumerate(prefs):
            if pref in hay:
                return (0, f"{idx:02d}")
        if "en" in hay or "eng" in hay:
            return (1, hay)
        return (2, hay)

    return sorted(deduped.values(), key=score)


def parse_hls_master_playlist(
    playlist_text: str,
    master_url: str,
    *,
    server_name: str = "",
    referer: str = "",
    user_agent: str = "",
    headers: dict[str, str] | None = None,
    subtitles: list[SubtitleTrack] | None = None,
) -> list[StreamSource]:
    """Mem-parsing master playlist HLS (#EXT-X-STREAM-INF) menjadi daftar resolusi."""
    if "#EXT-X-STREAM-INF" not in playlist_text:
        return []

    variants: list[StreamSource] = []
    lines = [line.strip() for line in playlist_text.splitlines() if line.strip()]
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if line.startswith("#EXT-X-STREAM-INF:"):
            res_match = re.search(r"RESOLUTION=\d+x(\d+)", line)
            quality = f"{res_match.group(1)}p" if res_match else "auto"
            if idx + 1 < len(lines) and not lines[idx + 1].startswith("#"):
                variant_url = urljoin(master_url, lines[idx + 1])
                variants.append(
                    StreamSource(
                        url=variant_url,
                        quality=quality,
                        server_name=server_name,
                        stream_type="hls",
                        referer=referer,
                        user_agent=user_agent,
                        headers=dict(headers or {}),
                        subtitles=list(subtitles or []),
                    )
                )
                idx += 2
                continue
        idx += 1

    return variants


def is_stream_playable(
    http: HttpClient,
    stream: StreamSource,
    *,
    timeout: int = 8,
    debug: DebugLogger | None = None,
) -> bool:
    """Pengecekan cepat apakah URL stream merespons 2xx (bukan 403/404/mati)."""
    logger = debug or http.debug
    hdrs = dict(stream.headers)
    if stream.stream_type == "mp4":
        hdrs.setdefault("Range", "bytes=0-1023")
    try:
        resp = http.get(
            stream.url,
            referer=stream.referer,
            headers=hdrs,
            timeout=timeout,
        )
    except Exception as exc:
        logger.log("PROBE", f"Stream tidak bisa diakses ({stream.url[:70]}): {exc}")
        return False

    if resp.status_code not in (200, 206):
        logger.log("PROBE", f"Stream mati HTTP {resp.status_code}: {stream.url[:70]}")
        return False

    if stream.stream_type == "hls":
        ct = resp.headers.get("content-type", "").lower()
        if "#EXTM3U" not in resp.text and "mpegurl" not in ct and "octet-stream" not in ct:
            logger.log("PROBE", f"Respon HLS tidak valid ({ct}): {stream.url[:70]}")
            return False

    return True


class EmbedExtractor:
    """Membongkar halaman player/iframe untuk mendapatkan URL stream & subtitle."""

    def __init__(
        self,
        http: HttpClient,
        *,
        preferred_sub_langs: list[str] | None = None,
        use_playwright: bool = False,
        playwright_timeout_ms: int = 20000,
        debug: DebugLogger | None = None,
    ) -> None:
        self.http = http
        self.preferred_sub_langs = preferred_sub_langs or [
            "id",
            "ind",
            "indonesia",
            "indonesian",
        ]
        self.use_playwright = use_playwright
        self.playwright_timeout_ms = playwright_timeout_ms
        self.debug = debug or http.debug

    def _extract_vidara(self, embed_url: str, server_name: str) -> list[StreamSource]:
        """Ekstraktor khusus vidara.to via POST /api/stream."""
        parsed = urlparse(embed_url)
        m = re.search(r"/(?:e|v|d|embed)/([A-Za-z0-9_-]+)", parsed.path)
        if not m:
            return []
        filecode = m.group(1)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        api_url = f"{origin}/api/stream"
        self.debug.log("VIDARA", f"Memanggil {api_url} (filecode={filecode})")

        try:
            resp = self.http.post_json(
                api_url,
                payload={"filecode": filecode},
                referer=embed_url,
                headers={"Origin": origin},
                timeout=12,
            )
        except Exception as exc:
            self.debug.log("VIDARA", f"Gagal memanggil API Vidara: {exc}")
            return []

        if resp.status_code != 200 or not resp.text.strip():
            return []

        try:
            data = json.loads(resp.text)
        except json.JSONDecodeError:
            return []

        stream_url = str(data.get("streaming_url") or data.get("url") or "").strip()
        if not stream_url.startswith("http"):
            return []

        subs: list[SubtitleTrack] = []
        raw_subs = data.get("subtitles") or []
        if isinstance(raw_subs, list):
            for item in raw_subs:
                if not isinstance(item, dict):
                    continue
                s_url = str(item.get("url") or item.get("file") or "").strip()
                if s_url.startswith("http"):
                    label = str(item.get("label") or item.get("lang") or "Subtitle")
                    lang = "id" if "ind" in label.lower() or label.lower() == "id" else label.lower()[:5]
                    subs.append(SubtitleTrack(url=s_url, language=lang, label=label))

        stream = StreamSource(
            url=stream_url,
            quality=_infer_quality(stream_url),
            server_name=f"{server_name} (Vidara)",
            stream_type=_infer_stream_type(stream_url),
            referer=f"{origin}/",
            user_agent=self.http.user_agent,
            headers={"Origin": origin},
            subtitles=sort_subtitles(subs, self.preferred_sub_langs),
        )
        self.debug.log("VIDARA", f"Stream ditemukan: {stream.url}")
        return [stream]

    def _extract_abyss_subtitles(self, enc: str) -> list[SubtitleTrack]:
        subs: list[SubtitleTrack] = []
        try:
            padded = enc + "=" * (-len(enc) % 4)
            raw = base64.b64decode(padded).decode("latin-1")
            data = json.loads(raw)
            md5_id = str(data.get("md5_id") or "")
            raw_subs = (data.get("config") or {}).get("subtitles") or []
            if not md5_id or not isinstance(raw_subs, list):
                return []
            for item in raw_subs:
                if not isinstance(item, dict):
                    continue
                slug = str(item.get("slug") or "").strip()
                if not slug:
                    continue
                sub_type = str(item.get("type") or "srt").strip() or "srt"
                raw_lang = str(item.get("lang") or "id").strip().lower()
                label = (
                    "Indonesia"
                    if raw_lang in ("id", "ind", "indonesia", "indonesian")
                    else raw_lang.title()
                )
                sub_url = f"https://cdn.iamcdn.net/subtitle/{md5_id}/{slug}.{sub_type}"
                subs.append(SubtitleTrack(url=sub_url, language=raw_lang, label=label))
        except Exception:
            return []
        return sort_subtitles(subs, self.preferred_sub_langs)

    def _extract_abyss(
        self, embed_url: str, server_name: str, referer: str
    ) -> list[StreamSource]:
        """Ekstraktor Abyss/HydraX (abyssplayer.com, playhydrax.com, abysscdn.com)."""
        self.debug.log("ABYSS", f"Mengambil halaman embed Abyss: {embed_url}")
        try:
            resp = self.http.get(embed_url, referer=referer, timeout=12)
        except Exception as exc:
            self.debug.log("ABYSS", f"Gagal buka Abyss: {exc}")
            return []

        m = re.search(r'(?:const|var|let)\s+datas\s*=\s*["\']([^"\']+)["\']', resp.text)
        if not m:
            return []

        enc = m.group(1)
        subs = self._extract_abyss_subtitles(enc)

        try:
            dec_resp = self.http.post_json(
                "https://enc-dec.app/api/dec-abyss",
                payload={"text": enc},
                referer="https://playhydrax.com/",
                headers={"Origin": "https://playhydrax.com"},
                timeout=12,
            )
            dec_json = json.loads(dec_resp.text)
        except Exception as exc:
            self.debug.log("ABYSS", f"Gagal dekripsi Abyss via enc-dec: {exc}")
            return []

        sources = (dec_json.get("result") or {}).get("sources") or []
        streams: list[StreamSource] = []
        for item in sources:
            if not isinstance(item, dict) or not item.get("status", True):
                continue
            src_url = str(item.get("url") or "").strip()
            if not src_url.startswith("http"):
                continue
            q_type = str(item.get("type") or "auto")
            streams.append(
                StreamSource(
                    url=src_url,
                    quality=_infer_quality(src_url, q_type),
                    server_name=f"{server_name} (Abyss)",
                    stream_type="mp4",
                    referer="https://abyssplayer.com/",
                    user_agent=self.http.user_agent,
                    headers={"Origin": "https://abyssplayer.com"},
                    subtitles=list(subs),
                )
            )
            self.debug.log("ABYSS", f"Stream [{q_type}]: {src_url[:80]}")

        return streams

    def extract_from_html(
        self,
        raw_html: str,
        page_url: str,
        *,
        server_name: str = "Embed",
        referer: str = "",
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[list[StreamSource], list[SubtitleTrack], list[str]]:
        """Mengekstrak stream, subtitle, dan nested iframe dari string HTML/JS."""
        normalized = _normalize_text(raw_html)
        unpacked_blocks = unpack_dean_edwards(raw_html)
        if unpacked_blocks:
            self.debug.log(
                "EMBED",
                f"Berhasil unpack {len(unpacked_blocks)} blok Dean Edwards packed JS dari {page_url}",
            )

        atob_blocks = _decode_atob_snippets(normalized)
        for blk in unpacked_blocks:
            atob_blocks.extend(_decode_atob_snippets(_normalize_text(blk)))

        corpus_parts = [normalized] + [_normalize_text(b) for b in unpacked_blocks] + atob_blocks
        corpus = "\n".join(corpus_parts)

        subtitles = self._extract_subtitles(corpus, page_url)
        stream_candidates: dict[str, StreamSource] = {}

        effective_referer = referer or page_url
        origin = _origin_from_url(page_url)
        base_headers = dict(extra_headers or {})
        if origin and "Origin" not in base_headers:
            base_headers["Origin"] = origin

        def add_stream(raw_url: str, explicit_quality: str = "") -> None:
            url = _normalize_url(raw_url, page_url)
            if not url or not url.startswith("http") or _is_ignored_url(url):
                return
            quality = _infer_quality(url, explicit_quality)
            if url not in stream_candidates:
                stream_candidates[url] = StreamSource(
                    url=url,
                    quality=quality,
                    server_name=server_name,
                    stream_type=_infer_stream_type(url),
                    referer=effective_referer,
                    user_agent=self.http.user_agent,
                    headers=dict(base_headers),
                    subtitles=list(subtitles),
                )
            elif stream_candidates[url].quality == "auto" and quality != "auto":
                stream_candidates[url].quality = quality

        # 1. Pola berlabel (JWPlayer/VideoJS/Clappr sources)
        for regex in (_LABELED_SOURCE_RE, _REVERSE_LABELED_SOURCE_RE):
            for m in regex.finditer(corpus):
                add_stream(m.group("url"), m.group("quality") or "")

        # 2. Pola generik URL .m3u8 / .mp4
        for m in _GENERIC_STREAM_RE.finditer(corpus):
            add_stream(m.group("url"))

        # 3. Pola path relatif HLS di packed JS (mis. "hls2":"/stream/abc.m3u8")
        for m in re.finditer(r'["\'](/[^"\'\s<>]+\.m3u8(?:\?[^"\'\s<>]*)?)["\']', corpus):
            add_stream(m.group(1))

        # 4. Nested iframe jika player membungkus iframe lain
        nested_iframes: list[str] = []
        for m in _IFRAME_SRC_RE.finditer(normalized):
            iframe_url = _normalize_url(m.group("url"), page_url)
            if (
                iframe_url
                and iframe_url.startswith("http")
                and iframe_url != page_url
                and not _is_ignored_url(iframe_url)
                and iframe_url not in nested_iframes
            ):
                nested_iframes.append(iframe_url)

        streams = list(stream_candidates.values())
        for stream in streams:
            self.debug.log(
                "STREAM",
                f"Ditemukan [{stream.stream_type.upper()}|{stream.quality}] {stream.url}",
            )

        return streams, subtitles, nested_iframes

    def _extract_subtitles(self, corpus: str, base_url: str) -> list[SubtitleTrack]:
        subs: list[SubtitleTrack] = []

        for m in _TRACK_TAG_RE.finditer(corpus):
            attrs_raw = m.group(1)
            attrs: dict[str, str] = {}
            for am in _ATTR_RE.finditer(attrs_raw):
                key = am.group(1).lower()
                val = am.group(2) or am.group(3) or am.group(4) or ""
                attrs[key] = val
            src = attrs.get("src") or attrs.get("data-src")
            if src:
                url = _normalize_url(src, base_url)
                if url and not _is_ignored_url(url):
                    subs.append(
                        SubtitleTrack(
                            url=url,
                            language=(attrs.get("srclang") or "id").lower(),
                            label=attrs.get("label") or attrs.get("srclang") or "Subtitle",
                        )
                    )

        for m in _JS_TRACK_RE.finditer(corpus):
            url = _normalize_url(m.group("url"), base_url)
            label = m.group("label").strip()
            if url and not _is_ignored_url(url):
                lang = "id" if any(k in label.lower() for k in ("ind", "id")) else label.lower()[:5]
                subs.append(SubtitleTrack(url=url, language=lang, label=label))

        for m in _GENERIC_SUB_RE.finditer(corpus):
            url = _normalize_url(m.group("url"), base_url)
            if url and not _is_ignored_url(url):
                low = url.lower()
                label = "Indonesia" if any(k in low for k in ("ind", "_id", "-id", ".id.")) else "Subtitle"
                lang = "id" if label == "Indonesia" else "und"
                subs.append(SubtitleTrack(url=url, language=lang, label=label))

        sorted_subs = sort_subtitles(subs, self.preferred_sub_langs)
        for sub in sorted_subs:
            self.debug.log("SUB", f"Ditemukan [{sub.label}/{sub.language}] {sub.url}")
        return sorted_subs

    def expand_hls_variants(self, stream: StreamSource) -> list[StreamSource]:
        """Jika URL adalah master .m3u8, ambil varian resolusi (1080p/720p/480p)."""
        if stream.stream_type != "hls":
            return [stream]
        try:
            resp = self.http.get(
                stream.url,
                referer=stream.referer,
                headers=stream.headers,
                timeout=min(self.http.timeout, 10),
            )
        except Exception as exc:
            self.debug.log("HLS", f"Gagal membaca master playlist {stream.url}: {exc}")
            return [stream]

        if resp.status_code >= 400 or "#EXT-X-STREAM-INF" not in resp.text:
            return [stream]

        variants = parse_hls_master_playlist(
            resp.text,
            resp.url or stream.url,
            server_name=stream.server_name,
            referer=stream.referer,
            user_agent=stream.user_agent,
            headers=stream.headers,
            subtitles=stream.subtitles,
        )
        if not variants:
            return [stream]

        self.debug.log(
            "HLS",
            f"Master playlist dipecah menjadi {len(variants)} resolusi: "
            + ", ".join(v.quality for v in variants),
        )
        return variants + [stream]

    def extract(
        self,
        embed_url: str,
        *,
        server_name: str = "Embed",
        referer: str = "",
        extra_headers: dict[str, str] | None = None,
        max_depth: int = 2,
        expand_hls: bool = True,
        use_playwright: bool | None = None,
        _visited: set[str] | None = None,
    ) -> list[StreamSource]:
        """Mengambil halaman embed dan mengekstrak daftar StreamSource."""
        visited = _visited if _visited is not None else set()
        if embed_url in visited:
            return []
        visited.add(embed_url)
        pw_enabled = self.use_playwright if use_playwright is None else use_playwright

        # 1. URL sudah langsung .m3u8 / .mp4
        if re.search(r"\.(?:m3u8|mp4)(?:\?|$)", embed_url, re.IGNORECASE):
            direct = StreamSource(
                url=embed_url,
                quality=_infer_quality(embed_url),
                server_name=server_name,
                stream_type=_infer_stream_type(embed_url),
                referer=referer or embed_url,
                user_agent=self.http.user_agent,
                headers=dict(extra_headers or {}),
            )
            return self.expand_hls_variants(direct) if expand_hls else [direct]

        # 2. Ekstraktor khusus host populer di situs film Indonesia
        low_url = embed_url.lower()
        specialized: list[StreamSource] = []
        if "vidara.to" in low_url or "vidara." in low_url:
            specialized = self._extract_vidara(embed_url, server_name)
        elif any(h in low_url for h in ("abyssplayer", "playhydrax", "abysscdn")):
            specialized = self._extract_abyss(embed_url, server_name, referer)

        if specialized:
            if expand_hls:
                out: list[StreamSource] = []
                for s in specialized:
                    out.extend(self.expand_hls_variants(s) if s.stream_type == "hls" and s.quality == "auto" else [s])
                return out
            return specialized

        # 3. Ekstraksi HTML/JS generik + packed JS unpacker
        self.debug.log("EMBED", f"Memproses embed [{server_name}]: {embed_url}")
        try:
            resp = self.http.get(
                embed_url,
                referer=referer,
                headers=extra_headers,
            )
        except Exception as exc:
            self.debug.log("EMBED", f"Request embed gagal ({embed_url}): {exc}")
            return []

        if resp.status_code >= 400:
            self.debug.log(
                "EMBED", f"HTTP {resp.status_code} saat membuka embed {embed_url}"
            )
            if pw_enabled:
                return self.extract_with_playwright(
                    embed_url, server_name=server_name, referer=referer
                )
            return []

        streams, page_subs, nested_iframes = self.extract_from_html(
            resp.text,
            resp.url or embed_url,
            server_name=server_name,
            referer=resp.url or embed_url,
            extra_headers=extra_headers,
        )

        # 4. Telusuri nested iframe bila ada
        if not streams and max_depth > 0 and nested_iframes:
            self.debug.log(
                "EMBED",
                f"Menemukan {len(nested_iframes)} nested iframe: {nested_iframes}",
            )
            for child_url in nested_iframes:
                child_streams = self.extract(
                    child_url,
                    server_name=server_name,
                    referer=resp.url or embed_url,
                    extra_headers=extra_headers,
                    max_depth=max_depth - 1,
                    expand_hls=False,
                    use_playwright=use_playwright,
                    _visited=visited,
                )
                for cs in child_streams:
                    if page_subs:
                        cs.subtitles = sort_subtitles(
                            cs.subtitles + page_subs, self.preferred_sub_langs
                        )
                    streams.append(cs)

        # 5. Fallback Playwright jika diaktifkan
        if not streams and pw_enabled:
            streams = self.extract_with_playwright(
                embed_url, server_name=server_name, referer=referer
            )
            for s in streams:
                if page_subs:
                    s.subtitles = sort_subtitles(
                        s.subtitles + page_subs, self.preferred_sub_langs
                    )

        if expand_hls and streams:
            expanded: list[StreamSource] = []
            seen_urls: set[str] = set()
            for s in streams:
                variants = self.expand_hls_variants(s) if s.quality == "auto" else [s]
                for v in variants:
                    if v.url not in seen_urls:
                        seen_urls.add(v.url)
                        expanded.append(v)
            return expanded

        return streams

    @staticmethod
    def _find_chromium_executable() -> str | None:
        """Mencari binary Chromium terpasang (cache ms-playwright atau browser sistem)."""
        from pathlib import Path
        import shutil

        cache_root = Path.home() / ".cache" / "ms-playwright"
        if cache_root.exists():
            for pattern in (
                "chromium-*/chrome-linux*/chrome",
                "chromium_headless_shell-*/chrome-linux*/headless_shell",
                "chromium-*/chrome-win*/chrome.exe",
            ):
                matches = sorted(cache_root.glob(pattern), reverse=True)
                for m in matches:
                    if m.is_file():
                        return str(m)

        for candidate in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
            found = shutil.which(candidate)
            if found:
                return found
        return None

    def extract_with_playwright(
        self,
        embed_url: str,
        *,
        server_name: str = "Embed",
        referer: str = "",
    ) -> list[StreamSource]:
        """Fallback headless browser untuk intercept request jaringan .m3u8/.mp4/.vtt/.srt."""
        try:
            from playwright.sync_api import sync_playwright  # type: ignore
        except ImportError:
            self.debug.log(
                "PLAYWRIGHT",
                "Playwright belum terpasang. Jalankan: pip install playwright && playwright install chromium",
            )
            return []

        self.debug.log("PLAYWRIGHT", f"Membuka {embed_url} di Chromium headless...")
        captured_streams: dict[str, StreamSource] = {}
        captured_subs: list[SubtitleTrack] = []

        with sync_playwright() as p:
            launch_kwargs: dict[str, object] = {
                "headless": True,
                "args": ["--disable-blink-features=AutomationControlled"],
            }
            try:
                browser = p.chromium.launch(**launch_kwargs)
            except Exception as exc:
                fallback_exe = self._find_chromium_executable()
                if not fallback_exe:
                    self.debug.log("PLAYWRIGHT", f"Gagal menjalankan Chromium: {exc}")
                    return []
                self.debug.log("PLAYWRIGHT", f"Memakai binary Chromium lokal: {fallback_exe}")
                launch_kwargs["executable_path"] = fallback_exe
                try:
                    browser = p.chromium.launch(**launch_kwargs)
                except Exception as exc2:
                    self.debug.log("PLAYWRIGHT", f"Chromium fallback gagal: {exc2}")
                    return []

            context = browser.new_context(
                user_agent=self.http.user_agent,
            )

            # Blokir aset berat (gambar/font) agar pemuatan halaman embed jauh lebih cepat
            def route_filter(route) -> None:
                if route.request.resource_type in ("image", "font"):
                    route.abort()
                else:
                    route.continue_()

            try:
                context.route("**/*", route_filter)
            except Exception:
                pass

            def record_stream(url: str, req_headers: dict[str, str], forced_type: str = "") -> None:
                if _is_ignored_url(url) or url in captured_streams:
                    return
                req_referer = req_headers.get("referer") or embed_url
                origin = req_headers.get("origin") or _origin_from_url(req_referer)
                headers = {"Origin": origin} if origin else {}
                stype = forced_type or _infer_stream_type(url)
                self.debug.log("PLAYWRIGHT", f"Intercept stream ({stype}): {url}")
                captured_streams[url] = StreamSource(
                    url=url,
                    quality=_infer_quality(url),
                    server_name=f"{server_name} (PW)",
                    stream_type=stype,
                    referer=req_referer,
                    user_agent=self.http.user_agent,
                    headers=headers,
                )

            def on_request(req) -> None:
                url = req.url
                if _is_ignored_url(url):
                    return
                if re.search(r"\.(?:m3u8|mp4)(?:\?|$)", url, re.IGNORECASE):
                    record_stream(url, req.headers)
                elif re.search(r"\.(?:vtt|srt|ass)(?:\?|$)", url, re.IGNORECASE):
                    self.debug.log("PLAYWRIGHT", f"Intercept subtitle: {url}")
                    low = url.lower()
                    lang = "id" if any(k in low for k in ("ind", "_id", "-id", ".id.")) else "und"
                    label = "Indonesia" if lang == "id" else "Subtitle"
                    captured_subs.append(SubtitleTrack(url=url, language=lang, label=label))

            def on_response(resp) -> None:
                url = resp.url
                if _is_ignored_url(url) or url in captured_streams:
                    return
                if resp.status >= 400:
                    return
                ct = (resp.headers.get("content-type") or "").lower()
                low_url = url.lower()
                if "mpegurl" in ct:
                    record_stream(url, resp.request.headers, forced_type="hls")
                    return
                if "video/mp4" in ct:
                    record_stream(url, resp.request.headers, forced_type="mp4")
                    return
                # Tangkap HLS tanpa ekstensi .m3u8 (mis. vidhide.org /hls/<token> bertipe text/plain)
                if ("/hls/" in low_url or "playlist" in low_url or "master" in low_url) and (
                    "text/" in ct or "octet-stream" in ct or not ct
                ):
                    try:
                        body = resp.text()
                        if body.lstrip().startswith("#EXTM3U"):
                            record_stream(url, resp.request.headers, forced_type="hls")
                    except Exception:
                        pass

            context.on("request", on_request)
            context.on("response", on_response)
            page = context.new_page()
            try:
                page.goto(
                    embed_url,
                    referer=referer or None,
                    wait_until="domcontentloaded",
                    timeout=self.playwright_timeout_ms,
                )
                for _ in range(12):
                    if captured_streams:
                        break
                    page.wait_for_timeout(300)

                if not captured_streams:
                    clicked = False
                    for selector in (
                        ".jw-icon-display",
                        ".vjs-big-play-button",
                        "button[aria-label='Play']",
                        ".plyr__control--overlaid",
                        "#play",
                        "video",
                    ):
                        try:
                            loc = page.locator(selector).first
                            if loc.is_visible(timeout=400):
                                loc.click(timeout=800)
                                clicked = True
                                break
                        except Exception:
                            continue
                    if not clicked:
                        try:
                            page.mouse.click(640, 360)
                        except Exception:
                            pass
                    for _ in range(12):
                        if captured_streams:
                            break
                        page.wait_for_timeout(300)
            except Exception as exc:
                self.debug.log("PLAYWRIGHT", f"Error saat memuat halaman: {exc}")
            finally:
                browser.close()

        sorted_subs = sort_subtitles(captured_subs, self.preferred_sub_langs)
        streams = list(captured_streams.values())
        for stream in streams:
            stream.subtitles = list(sorted_subs)
        return streams
