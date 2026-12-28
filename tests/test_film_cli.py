"""Skrip tes untuk memverifikasi ekstraktor embed, scraper, history, dan pemanggilan mpv."""

from __future__ import annotations

import base64
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import MagicMock, patch

# Pastikan root proyek ada di sys.path saat dijalankan langsung
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cache import TTLCache
from config_loader import AppConfig
from history import HistoryEntry, HistoryStore, format_timestamp
from main import build_arg_parser, pick_best_stream
from platform_utils import detect_platform
from player import (
    build_download_command,
    build_mpv_command,
    build_termux_intent_command,
    build_vlc_command,
    play_stream,
)
from poster import PosterRenderer
from providers.auto import AutoProvider
from providers.base import (
    BaseProvider,
    DebugLogger,
    HttpClient,
    HttpResponse,
    MovieDetails,
    MovieItem,
    StreamSource,
    SubtitleTrack,
)
from providers.embed_extractor import (
    EmbedExtractor,
    parse_hls_master_playlist,
    unpack_dean_edwards,
)
from providers.indo_scraper import IndoScraper
from providers.moviebox import MovieBoxProvider
from providers.muvipro import MuviproProvider
from watchlist import WatchlistStore

try:
    import textual  # noqa: F401

    HAS_TEXTUAL = True
except ImportError:
    HAS_TEXTUAL = False

try:
    import bs4  # noqa: F401

    HAS_BS4 = True
except ImportError:
    HAS_BS4 = False


class MockHttpClient(HttpClient):
    """HTTP client palsu untuk pengujian offline tanpa koneksi internet."""

    def __init__(self, responses: dict[str, HttpResponse], debug: DebugLogger | None = None):
        super().__init__(user_agent="TestAgent/1.0", debug=debug)
        self._responses = responses
        self.requests_log: list[tuple[str, str]] = []

    def get(self, url: str, *, referer: str = "", headers=None, params=None, timeout=None) -> HttpResponse:
        self.requests_log.append(("GET", url))
        self.debug.log("HTTP", f"GET {url} (mock)")
        resp = self._responses.get(url)
        if resp is None:
            return HttpResponse(url=url, status_code=404, text="")
        self.debug.log("HTTP", f"  Status: {resp.status_code}")
        return resp

    def post(self, url: str, *, data=None, referer: str = "", headers=None, timeout=None) -> HttpResponse:
        self.requests_log.append(("POST", url))
        self.debug.log("HTTP", f"POST {url} data={data} (mock)")
        resp = self._responses.get(url)
        if resp is None:
            return HttpResponse(url=url, status_code=404, text="")
        return resp

    def post_json(self, url: str, *, payload, referer: str = "", headers=None, timeout=None) -> HttpResponse:
        self.requests_log.append(("POST_JSON", url))
        self.debug.log("HTTP", f"POST(JSON) {url} (mock)")
        resp = self._responses.get(url)
        if resp is None:
            return HttpResponse(url=url, status_code=404, text="")
        return resp


class TestEmbedExtractor(unittest.TestCase):
    def test_unpack_dean_edwards_and_extract_m3u8(self) -> None:
        # Payload ter-pack yang jika dibongkar menjadi:
        # var player = {file:"https://cdn.example.com/hls/movie_720p/master.m3u8",sub:"https://cdn.example.com/sub/indo.vtt"};
        packed_html = """
        <html><body><script>
        eval(function(p,a,c,k,e,d){e=function(c){return c.toString(36)};if(!''.replace(/^/,String)){
        while(c--){d[c.toString(a)]=k[c]||c.toString(a)}k=[function(e){return d[e]}];
        e=function(){return'\\\\w+'};c=1};while(c--){if(k[c]){
        p=p.replace(new RegExp('\\\\b'+e(c)+'\\\\b','g'),k[c])}}return p}
        ('0 1={2:"3://4.5.6/7/8/9.a",b:"3://4.5.6/b/c.d"};',14,14,
        'var|player|file|https|cdn|example|com|hls|movie_720p|master|m3u8|sub|indo|vtt'.split('|'),0,{}))
        </script></body></html>
        """
        unpacked = unpack_dean_edwards(packed_html)
        self.assertEqual(len(unpacked), 1)
        self.assertIn("https://cdn.example.com/hls/movie_720p/master.m3u8", unpacked[0])
        self.assertIn("https://cdn.example.com/sub/indo.vtt", unpacked[0])

        http = MockHttpClient({})
        extractor = EmbedExtractor(http)
        streams, subs, iframes = extractor.extract_from_html(
            packed_html,
            "https://embed.example.com/v/abc123",
            server_name="Server Packed",
        )
        self.assertEqual(len(streams), 1)
        self.assertEqual(streams[0].url, "https://cdn.example.com/hls/movie_720p/master.m3u8")
        self.assertEqual(streams[0].quality, "720p")
        self.assertEqual(streams[0].referer, "https://embed.example.com/v/abc123")
        self.assertEqual(streams[0].headers.get("Origin"), "https://embed.example.com")
        self.assertEqual(len(subs), 1)
        self.assertEqual(subs[0].url, "https://cdn.example.com/sub/indo.vtt")
        self.assertEqual(iframes, [])

    def test_extract_jwplayer_atob_and_indonesian_subtitle_priority(self) -> None:
        encoded_mp4 = base64.b64encode(b"https://video.example.com/direct/film_480p.mp4").decode()
        sample_html = f"""
        <html><body>
        <video>
            <track kind="captions" src="/subs/en.vtt" srclang="en" label="English">
            <track kind="captions" src="/subs/id.srt" srclang="id" label="Bahasa Indonesia">
        </video>
        <script>
            var cfg = {{
                sources: [
                    {{ file: "https:\\/\\/stream.example.com\\/v\\/index_1080p.m3u8?token=xyz", label: "1080p" }}
                ]
            }};
            var backup = atob("{encoded_mp4}");
        </script>
        </body></html>
        """
        http = MockHttpClient({})
        extractor = EmbedExtractor(http)
        streams, subs, _ = extractor.extract_from_html(
            sample_html, "https://player.example.com/embed/99", server_name="JW"
        )
        urls = {s.url: s for s in streams}
        self.assertIn("https://stream.example.com/v/index_1080p.m3u8?token=xyz", urls)
        self.assertEqual(
            urls["https://stream.example.com/v/index_1080p.m3u8?token=xyz"].quality, "1080p"
        )
        self.assertIn("https://video.example.com/direct/film_480p.mp4", urls)
        self.assertEqual(urls["https://video.example.com/direct/film_480p.mp4"].stream_type, "mp4")

        # Subtitle Bahasa Indonesia harus diurutan pertama sebelum English
        self.assertEqual(len(subs), 2)
        self.assertEqual(subs[0].language, "id")
        self.assertEqual(subs[0].url, "https://player.example.com/subs/id.srt")

    def test_parse_hls_master_playlist(self) -> None:
        playlist = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=2800000,RESOLUTION=1920x1080
1080/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=1400000,RESOLUTION=1280x720
720/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=854x480
480/index.m3u8
"""
        variants = parse_hls_master_playlist(
            playlist,
            "https://cdn.example.com/hls/master.m3u8",
            server_name="HLS",
            referer="https://embed.example.com/",
        )
        self.assertEqual([v.quality for v in variants], ["1080p", "720p", "480p"])
        self.assertEqual(variants[1].url, "https://cdn.example.com/hls/720/index.m3u8")

    def test_nested_iframe_extraction_and_debug_output(self) -> None:
        buf = io.StringIO()
        debug = DebugLogger(enabled=True)
        outer_url = "https://wrapper.example.com/e/1"
        inner_url = "https://realplayer.example.com/play/1"
        master_url = "https://cdn.example.com/movie/master.m3u8"

        responses = {
            outer_url: HttpResponse(
                url=outer_url,
                status_code=200,
                text=f'<iframe src="{inner_url}"></iframe>',
            ),
            inner_url: HttpResponse(
                url=inner_url,
                status_code=200,
                text=f'<script>const hlsUrl = "{master_url}";</script>',
            ),
            master_url: HttpResponse(
                url=master_url,
                status_code=200,
                text="#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1200000,RESOLUTION=1280x720\n720p.m3u8\n",
            ),
        }
        http = MockHttpClient(responses, debug=debug)
        extractor = EmbedExtractor(http, debug=debug)

        with redirect_stderr(buf):
            streams = extractor.extract(outer_url, server_name="NestedServer")

        self.assertTrue(any(s.quality == "720p" for s in streams))
        self.assertTrue(any(s.url == "https://cdn.example.com/movie/720p.m3u8" for s in streams))
        debug_text = buf.getvalue()
        self.assertIn("[DEBUG][HTTP]", debug_text)
        self.assertIn(master_url, debug_text)


class TestPlayerAndDownload(unittest.TestCase):
    def setUp(self) -> None:
        self.config = AppConfig(
            mpv_path="mpv",
            mpv_extra_args=["--hwdec=auto-safe"],
            user_agent="Mozilla/5.0 TestBrowser",
        )
        self.stream = StreamSource(
            url="https://cdn.example.com/hls/720p.m3u8",
            quality="720p",
            server_name="Server 1",
            stream_type="hls",
            referer="https://embed.example.com/v/abc",
            user_agent="Mozilla/5.0 CustomUA",
            headers={"Origin": "https://embed.example.com", "X-Token": "abc123"},
            subtitles=[
                SubtitleTrack(
                    url="https://cdn.example.com/sub/indo.srt",
                    language="id",
                    label="Indonesia",
                )
            ],
        )

    def test_build_mpv_command_contains_headers_subtitles_and_resume(self) -> None:
        cmd = build_mpv_command(
            self.stream,
            self.config,
            title="Agak Laen (2024)",
            start_seconds=325.4,
            ipc_socket_path="/tmp/test-mpv.sock",
        )
        self.assertEqual(cmd[0], "mpv")
        self.assertIn("--referrer=https://embed.example.com/v/abc", cmd)
        self.assertIn("--user-agent=Mozilla/5.0 CustomUA", cmd)
        self.assertIn(
            "--http-header-fields=Origin: https://embed.example.com,X-Token: abc123", cmd
        )
        self.assertIn("--sub-file=https://cdn.example.com/sub/indo.srt", cmd)
        self.assertIn("--force-media-title=Agak Laen (2024)", cmd)
        self.assertIn("--start=325", cmd)
        self.assertIn("--input-ipc-server=/tmp/test-mpv.sock", cmd)
        self.assertIn(
            "--demuxer-lavf-o=allowed_extensions=ALL,http_persistent=0,http_multiple=0", cmd
        )
        self.assertNotIn("--demuxer-lavf-format=hls", cmd)
        self.assertEqual(cmd[-1], "https://cdn.example.com/hls/720p.m3u8")

        # Stream HLS tanpa ekstensi .m3u8 (mis. vidhide.org /hls/<token>) wajib pakai --demuxer-lavf-format=hls
        extless_hls = StreamSource(
            url="https://s1.vidhide.org/hls/abc123/index.txt",
            quality="1080p",
            stream_type="hls",
            referer="https://vidhide.org/",
        )
        cmd_extless = build_mpv_command(extless_hls, self.config)
        self.assertIn("--demuxer-lavf-format=hls", cmd_extless)

    def test_play_stream_invokes_mpv_subprocess(self) -> None:
        fake_proc = MagicMock()
        fake_proc.wait.return_value = 0

        with (
            patch("player.find_mpv_binary", return_value="/usr/bin/mpv"),
            patch("player.subprocess.Popen", return_value=fake_proc) as mock_popen,
        ):
            result = play_stream(
                self.stream,
                self.config,
                title="Film Uji",
                start_seconds=60,
                track_position=False,
                platform_override="linux",
            )

        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.position_seconds, 60.0)
        mock_popen.assert_called_once()
        invoked_cmd = mock_popen.call_args[0][0]
        self.assertEqual(invoked_cmd[0], "/usr/bin/mpv")
        self.assertIn("--referrer=https://embed.example.com/v/abc", invoked_cmd)
        self.assertIn("--sub-file=https://cdn.example.com/sub/indo.srt", invoked_cmd)

    def test_build_download_command_ytdlp_and_ffmpeg(self) -> None:
        out_dir = Path("/tmp/downloads")
        tool, cmd, _ = build_download_command(
            self.stream, self.config, title="Film: Uji/1", output_dir=out_dir, prefer_tool="yt-dlp"
        )
        self.assertEqual(tool, "yt-dlp")
        self.assertIn("--referer", cmd)
        self.assertIn("https://embed.example.com/v/abc", cmd)
        self.assertIn("--user-agent", cmd)

        tool_ff, cmd_ff, out_file = build_download_command(
            self.stream, self.config, title="Film: Uji/1", output_dir=out_dir, prefer_tool="ffmpeg"
        )
        self.assertEqual(tool_ff, "ffmpeg")
        self.assertIn("-headers", cmd_ff)
        self.assertIn("-bsf:a", cmd_ff)
        self.assertEqual(out_file.name, "Film_ Uji_1.mp4")


class TestHistoryAndCli(unittest.TestCase):
    def test_history_store_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = HistoryStore(Path(tmpdir) / "history.json")
            self.assertEqual(store.list_entries(), [])

            store.record(
                HistoryEntry(
                    title="Film Pertama",
                    url="https://mirror.example/film-1",
                    year="2024",
                    quality="1080p",
                    position_seconds=125,
                    duration_seconds=5400,
                )
            )
            store.record(
                HistoryEntry(
                    title="Film Kedua",
                    url="https://mirror.example/film-2",
                    year="2023",
                    quality="720p",
                    position_seconds=600,
                    duration_seconds=3600,
                )
            )
            entries = store.list_entries()
            self.assertEqual(len(entries), 2)
            self.assertEqual(entries[0].title, "Film Kedua")
            self.assertEqual(format_timestamp(3665), "01:01:05")
            self.assertIn("10:00/01:00:00", entries[0].progress_label())
            self.assertEqual(entries[0].resume_seconds(), 600.0)

            # Jika video sudah selesai / di ujung EOF, resume_seconds harus 0 (tidak langsung menutup mpv)
            finished = HistoryEntry(
                title="Film Selesai",
                url="https://mirror.example/done",
                position_seconds=22.7,
                duration_seconds=22.7,
            )
            self.assertEqual(finished.resume_seconds(), 0.0)

            self.assertTrue(store.remove("https://mirror.example/film-1"))
            self.assertEqual(len(store.list_entries()), 1)

    def test_quality_selection_and_cli_args(self) -> None:
        streams = [
            StreamSource(url="https://cdn/480.m3u8", quality="480p"),
            StreamSource(url="https://cdn/1080.m3u8", quality="1080p"),
            StreamSource(url="https://cdn/720.m3u8", quality="720p"),
        ]
        chosen_720 = pick_best_stream(
            streams, "720p", interactive=False, fzf_path="fzf", use_fzf=False
        )
        self.assertIsNotNone(chosen_720)
        self.assertEqual(chosen_720.quality, "720p")

        chosen_best = pick_best_stream(
            streams, "best", interactive=False, fzf_path="fzf", use_fzf=False
        )
        self.assertIsNotNone(chosen_best)
        self.assertEqual(chosen_best.quality, "1080p")

        args = build_arg_parser().parse_args(
            [
                "Agak",
                "Laen",
                "-q",
                "720p",
                "-g",
                "horror",
                "--page",
                "2",
                "--sub-pick",
                "--no-poster",
                "-d",
                "--debug",
                "--playwright",
            ]
        )
        self.assertEqual(args.query, ["Agak", "Laen"])
        self.assertEqual(args.quality, "720p")
        self.assertEqual(args.genre, "horror")
        self.assertEqual(args.page, 2)
        self.assertTrue(args.sub_pick)
        self.assertTrue(args.no_poster)
        self.assertTrue(args.download)
        self.assertTrue(args.debug)
        self.assertTrue(args.playwright)


@unittest.skipUnless(HAS_BS4, "beautifulsoup4 belum terpasang di Python ini")
class TestIndoScraper(unittest.TestCase):
    def test_search_mirror_failover_and_stream_extraction(self) -> None:
        m1 = "https://down.example"
        m2 = "https://aktif.example"
        search_html = """
        <html><body>
          <article class="item">
            <a class="poster" href="/film/agak-laen-2024/">
              <img src="/img/agak-laen.jpg">
            </a>
            <h2 class="entry-title">Agak Laen</h2>
            <span class="year">2024</span>
            <span class="quality">WEB-DL 1080p</span>
            <span class="rating">7.9</span>
          </article>
        </body></html>
        """
        detail_html = """
        <html><body>
          <h1 class="entry-title">Agak Laen (2024)</h1>
          <div class="player-embed">
            <iframe data-src="https://embed.example/e/direct1"></iframe>
          </div>
          <ul id="playeroptionsul">
            <li class="dooplay_player_option" data-post="42" data-nume="2" data-type="movie">Server AJAX</li>
          </ul>
          <a class="subtitle-download" href="https://subs.example/agak-laen-id.srt">Sub Indonesia</a>
        </body></html>
        """
        embed1_html = '<script>var src = "https://cdn.example/agak/720p.m3u8";</script>'
        ajax_json = json.dumps({"embed_url": "https://embed.example/e/ajax2"})
        embed2_html = '<script>var file = "https://cdn.example/agak/1080p.mp4";</script>'

        responses = {
            f"{m1}/?s=agak+laen": HttpResponse(url=f"{m1}/?s=agak+laen", status_code=503, text=""),
            f"{m2}/?s=agak+laen": HttpResponse(
                url=f"{m2}/?s=agak+laen", status_code=200, text=search_html
            ),
            f"{m2}/film/agak-laen-2024/": HttpResponse(
                url=f"{m2}/film/agak-laen-2024/", status_code=200, text=detail_html
            ),
            f"{m2}/wp-admin/admin-ajax.php": HttpResponse(
                url=f"{m2}/wp-admin/admin-ajax.php", status_code=200, text=ajax_json
            ),
            "https://embed.example/e/direct1": HttpResponse(
                url="https://embed.example/e/direct1", status_code=200, text=embed1_html
            ),
            "https://embed.example/e/ajax2": HttpResponse(
                url="https://embed.example/e/ajax2", status_code=200, text=embed2_html
            ),
        }

        http = MockHttpClient(responses)
        scraper = IndoScraper(http, mirrors=[m1, m2])

        results = scraper.search("agak laen")
        self.assertEqual(scraper.active_mirror, m2)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].title, "Agak Laen")
        self.assertEqual(results[0].year, "2024")
        self.assertEqual(results[0].quality, "WEB-DL 1080p")

        streams = scraper.get_streams(results[0].url)
        stream_urls = {s.url for s in streams}
        self.assertIn("https://cdn.example/agak/720p.m3u8", stream_urls)
        self.assertIn("https://cdn.example/agak/1080p.mp4", stream_urls)
        for s in streams:
            self.assertTrue(
                any(sub.url == "https://subs.example/agak-laen-id.srt" for sub in s.subtitles)
            )


class _DummyProvider(BaseProvider):
    def __init__(self, name: str, items: list[MovieItem], streams: list[StreamSource], fail_search: bool = False):
        super().__init__(MockHttpClient({}))
        self.name = name
        self._items = items
        self._streams = streams
        self._fail_search = fail_search

    def search(self, query: str) -> list[MovieItem]:
        if self._fail_search:
            raise ConnectionError(f"{self.name} down!")
        return list(self._items)

    def get_details(self, url: str) -> MovieDetails:
        return MovieDetails(title="Dummy", url=url)

    def get_streams(self, url: str) -> list[StreamSource]:
        return list(self._streams)


class TestAutoFailoverAndNewProviders(unittest.TestCase):
    def test_vidara_api_extractor(self) -> None:
        api_url = "https://vidara.to/api/stream"
        master_url = "https://cdn.example/hls/master.m3u8"
        responses = {
            api_url: HttpResponse(
                url=api_url,
                status_code=200,
                text=json.dumps(
                    {
                        "streaming_url": master_url,
                        "subtitles": [{"url": "https://cdn.example/sub/id.vtt", "label": "Indonesian"}],
                    }
                ),
            ),
            master_url: HttpResponse(
                url=master_url,
                status_code=200,
                text="#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1500000,RESOLUTION=1280x720\n720.m3u8\n",
            ),
        }
        http = MockHttpClient(responses)
        extractor = EmbedExtractor(http)
        streams = extractor.extract("https://vidara.to/e/abc123XYZ", server_name="Player 4")
        self.assertTrue(any(s.url == "https://cdn.example/hls/720.m3u8" for s in streams))
        self.assertEqual(streams[0].referer, "https://vidara.to/")
        self.assertEqual(streams[0].subtitles[0].url, "https://cdn.example/sub/id.vtt")

    def test_moviebox_provider_search_and_streams_with_indo_sub(self) -> None:
        home_url = "https://h5-api.aoneroom.com/wefeed-h5api-bff/home?host=themoviebox.org"
        search_url = "https://h5-api.aoneroom.com/wefeed-h5api-bff/subject/search"
        detail_url = "https://h5-api.aoneroom.com/wefeed-h5api-bff/detail?detailPath=agak-laen-xyz"
        play_url = (
            "https://h5.aoneroom.com/wefeed-h5-bff/web/subject/play"
            "?subjectId=999&se=0&ep=0&detail_path=agak-laen-xyz"
        )
        cap_url = (
            "https://h5.aoneroom.com/wefeed-h5-bff/web/subject/caption"
            "?format=MP4&id=st1&subjectId=999&detail_path=agak-laen-xyz"
        )
        responses = {
            home_url: HttpResponse(
                url=home_url,
                status_code=200,
                text="{}",
                headers={"x-user": json.dumps({"token": "tok123"})},
            ),
            search_url: HttpResponse(
                url=search_url,
                status_code=200,
                text=json.dumps(
                    {
                        "data": {
                            "items": [
                                {
                                    "detailPath": "agak-laen-xyz",
                                    "title": "Agak Laen",
                                    "releaseDate": "2024-02-01",
                                    "imdbRatingValue": "7.9",
                                    "subjectType": 1,
                                }
                            ]
                        }
                    }
                ),
            ),
            detail_url: HttpResponse(
                url=detail_url,
                status_code=200,
                text=json.dumps(
                    {
                        "data": {
                            "subject": {
                                "subjectId": "999",
                                "title": "Agak Laen",
                                "releaseDate": "2024-02-01",
                            },
                            "resource": {"seasons": []},
                        }
                    }
                ),
            ),
            play_url: HttpResponse(
                url=play_url,
                status_code=200,
                text=json.dumps(
                    {
                        "data": {
                            "hasResource": True,
                            "streams": [
                                {
                                    "id": "st1",
                                    "url": "https://cdn.example/agak_720.mp4",
                                    "resolutions": "720",
                                }
                            ],
                        }
                    }
                ),
            ),
            cap_url: HttpResponse(
                url=cap_url,
                status_code=200,
                text=json.dumps(
                    {
                        "data": {
                            "captions": [
                                {"lan": "en", "lanName": "English", "url": "https://cdn.example/en.srt"},
                                {"lan": "in_id", "lanName": "Indonesian", "url": "https://cdn.example/id.srt"},
                            ]
                        }
                    }
                ),
            ),
        }
        provider = MovieBoxProvider(MockHttpClient(responses))
        items = provider.search("Agak Laen")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].provider, "moviebox")
        self.assertEqual(items[0].year, "2024")

        streams = provider.get_streams(items[0].url)
        self.assertEqual(len(streams), 1)
        self.assertEqual(streams[0].quality, "720p")
        self.assertEqual(streams[0].referer, "https://123movienow.cc/")
        self.assertEqual(streams[0].subtitles[0].language, "id")
        self.assertEqual(streams[0].subtitles[0].url, "https://cdn.example/id.srt")

    def test_auto_provider_parallel_search_and_failover(self) -> None:
        broken_search = _DummyProvider("down_site", [], [], fail_search=True)
        empty_stream_provider = _DummyProvider(
            "ngefilm",
            [MovieItem(title="Agak Laen", url="https://ngefilm/agak", year="2024", provider="ngefilm")],
            [],  # stream kosong/mati
        )
        healthy_backup = _DummyProvider(
            "moviebox",
            [MovieItem(title="Agak Laen", url="https://moviebox/agak", year="2024", provider="moviebox")],
            [StreamSource(url="https://cdn/agak_720.mp4", quality="720p", server_name="MovieBox")],
        )

        auto = AutoProvider(
            MockHttpClient({}),
            [broken_search, empty_stream_provider, healthy_backup],
            verify_streams=False,
        )

        # Search harus tetap sukses walau 'down_site' melempar ConnectionError
        results = auto.search("Agak Laen")
        self.assertEqual(len(results), 2)
        self.assertIn("down_site", auto.last_search_errors)

        # Pilih hasil dari 'ngefilm' yang stream-nya mati -> harus otomatis failover ke 'moviebox'
        picked = next(r for r in results if r.provider == "ngefilm")
        streams, winner, win_url = auto.get_streams_with_failover(picked)
        self.assertEqual(winner, "moviebox")
        self.assertEqual(win_url, "https://moviebox/agak")
        self.assertEqual(len(streams), 1)
        self.assertEqual(streams[0].url, "https://cdn/agak_720.mp4")


class TestCrossPlatformAndWatchlist(unittest.TestCase):
    def test_termux_and_vlc_player_commands(self) -> None:
        cfg = AppConfig(user_agent="TestUA/1.0")
        stream = StreamSource(
            url="https://cdn.example/video.mp4",
            quality="720p",
            referer="https://ref.example/",
            subtitles=[SubtitleTrack(url="https://cdn.example/sub_id.srt")],
        )
        t_mpv = build_termux_intent_command(stream, title="Agak Laen", target="mpv")
        self.assertIn("is.xyz.mpv/.MPVActivity", t_mpv)
        self.assertIn("https://cdn.example/video.mp4", t_mpv)
        self.assertIn("https://cdn.example/sub_id.srt", t_mpv)

        t_vlc = build_termux_intent_command(stream, title="Agak Laen", target="vlc")
        self.assertIn("org.videolan.vlc/org.videolan.vlc.gui.video.VideoPlayerActivity", t_vlc)
        self.assertIn("subtitles_location", t_vlc)

        vlc_cmd = build_vlc_command(stream, cfg, title="Agak Laen", start_seconds=90)
        self.assertIn("--http-referrer=https://ref.example/", vlc_cmd)
        self.assertIn("--start-time=90", vlc_cmd)
        self.assertIn("--sub-file=https://cdn.example/sub_id.srt", vlc_cmd)

        # Simulasikan pemanggilan play_stream pada Android Termux
        fake_run = MagicMock(returncode=0)
        with (
            patch("player.shutil.which", return_value="/system/bin/am"),
            patch("player.subprocess.run", return_value=fake_run) as mock_run,
        ):
            res = play_stream(stream, cfg, title="Agak Laen", platform_override="android_termux")
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.backend, "termux_mpv")
        mock_run.assert_called_once()

    def test_detect_platform_termux_env(self) -> None:
        with patch.dict("os.environ", {"TERMUX_VERSION": "0.118.0"}):
            self.assertEqual(detect_platform(), "android_termux")

    def test_watchlist_store_toggle(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = WatchlistStore(Path(tmpdir) / "watchlist.json")
            movie = MovieItem(title="Agak Laen", url="https://mb/agak", year="2024", provider="moviebox")
            self.assertFalse(store.contains(movie.url))
            self.assertTrue(store.toggle(movie))
            self.assertTrue(store.contains(movie.url))
            self.assertEqual(len(store.list_entries()), 1)
            self.assertFalse(store.toggle(movie))
            self.assertEqual(len(store.list_entries()), 0)

    def test_poster_halfblock_and_chafa_renderer(self) -> None:
        # 2x2 pixel RGB24 (top row merah, bottom row biru) -> 1 baris berisi 2 blok '▀'
        rgb = bytes([255, 0, 0, 255, 0, 0, 0, 0, 255, 0, 0, 255])
        ansi = PosterRenderer.rgb_bytes_to_halfblock_ansi(rgb, width=2, pixel_height=2)
        self.assertIn("\x1b[38;2;255;0;0;48;2;0;0;255m▀", ansi)
        self.assertEqual(ansi.count("▀"), 2)

        fake_proc = MagicMock(returncode=0, stdout=b"\x1b[?25l\x1b[31m##\x1b[0m\x1b[?25h\n")
        with (
            patch("poster.shutil.which", return_value="/usr/bin/chafa"),
            patch("poster.subprocess.run", return_value=fake_proc) as mock_run,
        ):
            out = PosterRenderer.render_bytes(b"fakeimg", width=10, height=5)
        self.assertIn("##", out)
        self.assertNotIn("\x1b[?25l", out)
        self.assertNotIn("\x1b[?25h", out)
        called_cmd = mock_run.call_args[0][0]
        self.assertIn("--probe=off", called_cmd)


@unittest.skipUnless(HAS_TEXTUAL, "textual belum terpasang")
class TestTuiApp(unittest.IsolatedAsyncioTestCase):
    async def test_tui_mounts_catalog_details_and_watchlist(self) -> None:
        from tui import FilmTuiApp

        movie = MovieItem(
            title="Agak Laen",
            url="https://moviebox/agak-laen",
            year="2024",
            quality="HD",
            rating="7.8",
            provider="moviebox",
        )
        dummy = _DummyProvider("moviebox", [movie], [])
        dummy.get_catalog = lambda category="trending", page=1: [movie]  # type: ignore[method-assign]
        dummy.get_details = lambda url: MovieDetails(  # type: ignore[method-assign]
            title="Agak Laen",
            url=url,
            year="2024",
            rating="7.8",
            synopsis="Empat sahabat mengelola rumah hantu di pasar malam.",
            genres=["Comedy", "Horror"],
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = AppConfig(
                history_file=str(Path(tmpdir) / "history.json"),
                watchlist_file=str(Path(tmpdir) / "watchlist.json"),
            )
            app = FilmTuiApp(cfg, provider=dummy, enable_poster=False)
            async with app.run_test(size=(120, 36)) as pilot:
                await pilot.pause(0.25)
                self.assertIsNotNone(app.selected_movie)
                self.assertEqual(app.selected_movie.title, "Agak Laen")

                # Toggle watchlist lewat shortcut keyboard 'b'
                await pilot.press("b")
                await pilot.pause(0.1)
                self.assertTrue(app.watchlist.contains(movie.url))

                # Navigasi tab dengan panah kiri (Trending -> Riwayat -> Watchlist)
                await pilot.press("left")
                await pilot.pause(0.1)
                self.assertEqual(app.active_category, "history")
                await pilot.press("left")
                await pilot.pause(0.1)
                self.assertEqual(app.active_category, "watchlist")
                self.assertEqual(len(app.current_items), 1)

                # Panah kanan kembali ke Riwayat lalu Trending
                await pilot.press("right")
                await pilot.pause(0.1)
                self.assertEqual(app.active_category, "history")

    async def test_tui_typing_d_never_downloads_and_arrow_tabs_work(self) -> None:
        from textual.widgets import Input, ListView
        from tui import FilmTuiApp

        movie = MovieItem(title="Dune", url="https://mb/dune", year="2021", provider="moviebox")
        dummy = _DummyProvider("moviebox", [movie], [])
        dummy.get_catalog = lambda category="trending", page=1: [movie]  # type: ignore[method-assign]
        dummy.get_details = lambda url: MovieDetails(title="Dune", url=url)  # type: ignore[method-assign]

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = AppConfig(
                history_file=str(Path(tmpdir) / "history.json"),
                watchlist_file=str(Path(tmpdir) / "watchlist.json"),
            )
            app = FilmTuiApp(cfg, provider=dummy, enable_poster=False)
            with patch.object(app, "_playback_worker") as mock_play:
                async with app.run_test(size=(120, 36)) as pilot:
                    await pilot.pause(0.25)
                    # Awalnya fokus di movie-list, tekan 'd' tidak boleh memicu download
                    self.assertIsInstance(app.focused, ListView)
                    await pilot.press("d")
                    await pilot.pause(0.1)
                    mock_play.assert_not_called()

                    # Tekan '/' -> ketik "dune" -> tidak boleh memicu download/shortcut lain
                    await pilot.press("/", "d", "u", "n", "e")
                    await pilot.pause(0.1)
                    self.assertIsInstance(app.focused, Input)
                    self.assertEqual(app.query_one("#search-input", Input).value, "dune")
                    mock_play.assert_not_called()

                    # Tekan Escape -> fokus kembali ke movie-list, panah kanan pindah ke Film Indo
                    await pilot.press("escape")
                    await pilot.pause(0.1)
                    self.assertIsInstance(app.focused, ListView)
                    await pilot.press("right")
                    await pilot.pause(0.15)
                    self.assertEqual(app.active_category, "indonesia")

    async def test_tui_handles_bracket_markup_in_title_and_synopsis_without_crash(self) -> None:
        from tui import FilmTuiApp

        tricky_movie = MovieItem(
            title="The Secret [Indonesian] [/bold]",
            url="https://blurayufr.site/tricky/",
            year="2021",
            quality="[WEB-DL]",
            provider="blurayufr",
        )
        tricky_synopsis = (
            '[restabs alignment="osc-tabs-center" responsive="true"]'
            '[restab title="Synopsis & Information" active="active"]'
            "Seorang pengemudi truk derek mengalami kejadian aneh.[/restab][/restabs]"
        )
        dummy = _DummyProvider("blurayufr", [tricky_movie], [])
        dummy.get_catalog = lambda category="trending", page=1: [tricky_movie]  # type: ignore[method-assign]
        dummy.get_details = lambda url: MovieDetails(  # type: ignore[method-assign]
            title=tricky_movie.title,
            url=url,
            synopsis=tricky_synopsis,
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = AppConfig(
                history_file=str(Path(tmpdir) / "history.json"),
                watchlist_file=str(Path(tmpdir) / "watchlist.json"),
            )
            app = FilmTuiApp(cfg, provider=dummy, enable_poster=False)
            async with app.run_test(size=(120, 36)) as pilot:
                await pilot.pause(0.25)
                self.assertIsNotNone(app.selected_movie)
                self.assertEqual(app.selected_movie.title, tricky_movie.title)

    async def test_tui_playability_indicators_and_visual_alerts(self) -> None:
        from textual.containers import Center
        from textual.widgets import Static
        from tui import FilmTuiApp, format_playability_badge

        css_hi, txt_hi = format_playability_badge("high", "Sub Indo")
        self.assertEqual(css_hi, "play-high")
        self.assertIn("PELUANG TINGGI", txt_hi)
        css_lo, txt_lo = format_playability_badge("low", "Belum rilis")
        self.assertEqual(css_lo, "play-low")
        self.assertIn("TIDAK BISA DIPUTAR", txt_lo)

        m_ok = MovieItem(
            title="Film Aktif",
            url="https://mb/ok",
            year="2025",
            provider="moviebox",
            playability="high",
            playability_note="Siap diputar",
        )
        m_dead = MovieItem(
            title="Film Mati",
            url="https://ng/dead",
            year="2024",
            provider="ngefilm",
            playability="medium",
            playability_note="Perlu cek server",
        )
        dummy = _DummyProvider("auto", [m_ok, m_dead], [])
        dummy.get_catalog = lambda category="trending", page=1: [m_ok, m_dead]  # type: ignore[method-assign]
        dummy.get_details = lambda url: MovieDetails(  # type: ignore[method-assign]
            title="Detail",
            url=url,
            playability="low" if "dead" in url else "high",
            playability_note="Server mati" if "dead" in url else "API langsung",
        )
        dummy.search = lambda query, page=1: []  # type: ignore[method-assign]

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = AppConfig(
                history_file=str(Path(tmpdir) / "history.json"),
                watchlist_file=str(Path(tmpdir) / "watchlist.json"),
            )
            app = FilmTuiApp(cfg, provider=dummy, enable_poster=False)
            async with app.run_test(size=(120, 36)) as pilot:
                await pilot.pause(0.25)
                badge = app.query_one("#detail-playability", Static)
                self.assertFalse(badge.has_class("hidden"))
                self.assertTrue(badge.has_class("play-high"))

                # Tekan 's' saat tidak ada stream -> alert error muncul + status berubah jadi play-low
                await pilot.press("s")
                await pilot.pause(0.25)
                alert = app.query_one("#alert-banner", Static)
                self.assertFalse(alert.has_class("hidden"))
                self.assertTrue(alert.has_class("alert-error"))
                self.assertTrue(badge.has_class("play-low"))

                # Pencarian tanpa hasil -> visual empty-art card tampil
                app._start_search("tidak-ada-film-xyz", page=1)
                await pilot.pause(0.25)
                self.assertFalse(app.query_one("#list-empty-box", Center).has_class("hidden"))

    async def test_tui_genre_filter(self) -> None:
        from tui import FilmTuiApp

        horror_movie = MovieItem(
            title="Cek Khodam",
            url="https://moviebox/cek-khodam",
            year="2026",
            quality="HD",
            provider="moviebox",
        )
        dummy = _DummyProvider("moviebox", [], [])
        dummy.get_by_genre = lambda genre, country="All", page=1: [horror_movie]  # type: ignore[method-assign]
        dummy.get_details = lambda url: MovieDetails(title="Cek Khodam", url=url)  # type: ignore[method-assign]

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = AppConfig(
                history_file=str(Path(tmpdir) / "history.json"),
                watchlist_file=str(Path(tmpdir) / "watchlist.json"),
            )
            app = FilmTuiApp(cfg, provider=dummy, initial_genre="Horror", enable_poster=False)
            async with app.run_test(size=(120, 36)) as pilot:
                await pilot.pause(0.25)
                self.assertEqual(len(app.current_items), 1)
                self.assertEqual(app.current_items[0].title, "Cek Khodam")

    async def test_tui_pagination_and_stream_subtitle_pickers(self) -> None:
        from textual.widgets import Select
        from tui import FilmTuiApp

        p1 = MovieItem(title="Film Hal 1", url="https://mb/f1", year="2025", provider="moviebox")
        p2 = MovieItem(title="Film Hal 2", url="https://mb/f2", year="2026", provider="moviebox")
        streams = [
            StreamSource(
                url="https://cdn/f1_1080.mp4",
                quality="1080p",
                server_name="MovieBox",
                subtitles=[
                    SubtitleTrack(url="https://cdn/id.srt", language="id", label="Indonesian"),
                    SubtitleTrack(url="https://cdn/en.srt", language="en", label="English"),
                ],
            ),
            StreamSource(
                url="https://cdn/f1_720.mp4",
                quality="720p",
                server_name="MovieBox",
                subtitles=[
                    SubtitleTrack(url="https://cdn/id.srt", language="id", label="Indonesian"),
                ],
            ),
        ]
        dummy = _DummyProvider("moviebox", [p1], streams)
        dummy.get_catalog = lambda category="trending", page=1: [p1] if page == 1 else [p2]  # type: ignore[method-assign]
        dummy.get_details = lambda url: MovieDetails(title="Film Detail", url=url)  # type: ignore[method-assign]

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = AppConfig(
                history_file=str(Path(tmpdir) / "history.json"),
                watchlist_file=str(Path(tmpdir) / "watchlist.json"),
            )
            app = FilmTuiApp(cfg, provider=dummy, enable_poster=False)
            async with app.run_test(size=(120, 38)) as pilot:
                await pilot.pause(0.25)
                self.assertEqual(app.current_page, 1)
                self.assertEqual(app.current_items[0].title, "Film Hal 1")

                # Muat server & subtitle secara interaktif lewat shortcut 's'
                await pilot.press("s")
                await pilot.pause(0.25)
                self.assertEqual(len(app.loaded_streams), 2)
                self.assertFalse(app.query_one("#stream-select", Select).has_class("hidden"))
                self.assertFalse(app.query_one("#subtitle-select", Select).has_class("hidden"))

                chosen = app._selected_stream_with_chosen_sub()
                self.assertIsNotNone(chosen)
                self.assertEqual(chosen.quality, "720p")  # default config quality 720p
                self.assertEqual(chosen.subtitles[0].language, "id")

                # Pindah ke halaman 2 dengan ']' lalu kembali ke halaman 1 dengan '['
                await pilot.press("]")
                await pilot.pause(0.25)
                self.assertEqual(app.current_page, 2)
                self.assertEqual(app.current_items[0].title, "Film Hal 2")

                await pilot.press("[")
                await pilot.pause(0.25)
                self.assertEqual(app.current_page, 1)
                self.assertEqual(app.current_items[0].title, "Film Hal 1")

    async def test_tui_refresh_resets_cache_and_reloads(self) -> None:
        from tui import FilmTuiApp

        calls = {"catalog": 0}
        m1 = MovieItem(title="Cache Movie", url="https://mb/c1", year="2026", provider="moviebox")

        class _CountingProvider(_DummyProvider):
            def get_catalog(self, category: str = "trending", page: int = 1) -> list[MovieItem]:
                calls["catalog"] += 1
                return [m1]

        sub = _CountingProvider("moviebox", [m1], [])
        auto = AutoProvider(MockHttpClient({}), [sub], verify_streams=False)

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = AppConfig(
                history_file=str(Path(tmpdir) / "history.json"),
                watchlist_file=str(Path(tmpdir) / "watchlist.json"),
            )
            app = FilmTuiApp(cfg, provider=auto, enable_poster=False)
            async with app.run_test(size=(120, 36)) as pilot:
                await pilot.pause(0.25)
                self.assertEqual(calls["catalog"], 1)
                self.assertIsNotNone(auto.peek_catalog("trending", page=1))

                # Pindah ke watchlist lalu balik ke trending -> pakai cache (tanpa panggil provider lagi)
                await pilot.press("left", "left")
                await pilot.pause(0.1)
                await pilot.press("right", "right")
                await pilot.pause(0.15)
                self.assertEqual(calls["catalog"], 1)

                # Tekan 'r' -> reset cache & muat ulang dari provider
                await pilot.press("r")
                await pilot.pause(0.25)
                self.assertEqual(calls["catalog"], 2)


class TestCacheAndCircuitBreaker(unittest.TestCase):
    def test_ttl_cache_expiry_eviction_and_clear(self) -> None:
        import time

        cache: TTLCache[str, int] = TTLCache(ttl_seconds=0.12, max_size=2)
        cache.set("a", 1)
        cache.set("b", 2)
        self.assertEqual(cache.get("a"), 1)
        # 'a' baru saja diakses -> 'b' yang dievicted saat 'c' masuk
        cache.set("c", 3)
        self.assertIsNone(cache.get("b"))
        self.assertEqual(cache.get("a"), 1)
        self.assertEqual(cache.get("c"), 3)

        time.sleep(0.15)
        self.assertIsNone(cache.get("a"))
        self.assertIsNone(cache.get("c"))

        cache.set("x", 99)
        cache.clear()
        self.assertIsNone(cache.get("x"))
        self.assertEqual(len(cache), 0)

    def test_circuit_breaker_skips_dead_provider_and_recovers_on_clear(self) -> None:
        call_counts = {"dead": 0, "ok": 0}

        class _CountingFail(_DummyProvider):
            def search(self, query: str) -> list[MovieItem]:
                call_counts[self.name] += 1
                if self._fail_search:
                    raise ConnectionError("down")
                return list(self._items)

        dead = _CountingFail("dead", [], [], fail_search=True)
        ok = _CountingFail(
            "ok",
            [MovieItem(title="Agak Laen", url="https://ok/1", year="2024", provider="ok")],
            [],
        )
        auto = AutoProvider(
            MockHttpClient({}),
            [dead, ok],
            verify_streams=False,
            failure_threshold=2,
            cooldown_seconds=300.0,
        )

        # Query 1 & 2 gagal di 'dead' -> setelah 2 kegagalan, 'dead' masuk cooldown
        auto.search("q1")
        auto.search("q2")
        self.assertEqual(call_counts["dead"], 2)
        self.assertIn("dead", auto.health.cooldown_providers())

        # Query 3: 'dead' harus dilewati sama sekali (call_counts['dead'] tetap 2)
        res3 = auto.search("q3")
        self.assertEqual(len(res3), 1)
        self.assertEqual(call_counts["dead"], 2)
        self.assertIn("cooldown", auto.last_search_errors.get("dead", ""))

        # Reset via clear_cache() -> 'dead' dicoba lagi pada query 4
        auto.clear_cache()
        self.assertEqual(auto.health.cooldown_providers(), [])
        auto.search("q4")
        self.assertEqual(call_counts["dead"], 3)

    def test_search_deadline_returns_fast_without_waiting_slow_provider(self) -> None:
        import time

        class _SlowProvider(_DummyProvider):
            def search(self, query: str) -> list[MovieItem]:
                time.sleep(2.0)
                return [MovieItem(title="Late", url="https://slow/1", provider="slow")]

        fast = _DummyProvider(
            "fast",
            [MovieItem(title="Cepat", url="https://fast/1", provider="fast")],
            [],
        )
        slow = _SlowProvider("slow", [], [])
        auto = AutoProvider(
            MockHttpClient({}),
            [fast, slow],
            verify_streams=False,
            search_deadline_s=0.25,
        )

        t0 = time.monotonic()
        results = auto.search("cepat")
        elapsed = time.monotonic() - t0

        self.assertLess(elapsed, 0.8)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].provider, "fast")
        self.assertIn("Timeout", auto.last_search_errors.get("slow", ""))

    def test_auto_provider_catalog_and_search_cache_hits(self) -> None:
        counts = {"cat": 0, "search": 0}
        item = MovieItem(title="Film Cache", url="https://mb/fc", year="2026", provider="mb")

        class _CountProv(_DummyProvider):
            def get_catalog(self, category: str = "trending", page: int = 1) -> list[MovieItem]:
                counts["cat"] += 1
                return [item]

            def search(self, query: str, page: int = 1) -> list[MovieItem]:
                counts["search"] += 1
                return [item]

        auto = AutoProvider(MockHttpClient({}), [_CountProv("mb", [item], [])], verify_streams=False)
        self.assertEqual(len(auto.get_catalog("trending", page=1)), 1)
        self.assertEqual(len(auto.get_catalog("trending", page=1)), 1)
        self.assertEqual(counts["cat"], 1)
        self.assertIsNotNone(auto.peek_catalog("trending", page=1))

        self.assertEqual(len(auto.search("Film Cache", page=1)), 1)
        self.assertEqual(len(auto.search("film cache", page=1)), 1)
        self.assertEqual(counts["search"], 1)
        self.assertIsNotNone(auto.peek_search("Film Cache", page=1))

        auto.clear_cache()
        self.assertIsNone(auto.peek_catalog("trending", page=1))
        self.assertEqual(len(auto.get_catalog("trending", page=1)), 1)
        self.assertEqual(counts["cat"], 2)

    @unittest.skipUnless(HAS_BS4, "beautifulsoup4 belum terpasang di Python ini")
    def test_muvipro_detail_cache_reuse_and_thread_safe_extract(self) -> None:
        detail_url = "https://muvi.example/nonton-uji-2026/"
        tab2_url = f"{detail_url}?player=2"
        embed1 = "https://embed.example/p1"
        embed2 = "https://embed.example/p2"

        detail_html = f"""
        <html><body>
          <h1 class="entry-title">Film Uji (2026)</h1>
          <div class="gmr-embed-responsive"><iframe src="{embed1}"></iframe></div>
          <div class="muvipro-player-tabs"><a href="{tab2_url}">Player 2</a></div>
        </body></html>
        """
        tab2_html = f"""
        <html><body>
          <div class="gmr-embed-responsive"><iframe src="{embed2}"></iframe></div>
        </body></html>
        """
        responses = {
            detail_url: HttpResponse(url=detail_url, status_code=200, text=detail_html),
            tab2_url: HttpResponse(url=tab2_url, status_code=200, text=tab2_html),
            embed1: HttpResponse(
                url=embed1, status_code=200, text='<script>var src="https://cdn.example/a_720p.m3u8";</script>'
            ),
            embed2: HttpResponse(
                url=embed2, status_code=200, text='<script>var src="https://cdn.example/b_1080p.mp4";</script>'
            ),
        }
        http = MockHttpClient(responses)
        prov = MuviproProvider("muvi", http, ["https://muvi.example"], use_playwright=True)

        details = prov.get_details(detail_url)
        self.assertEqual(len(details.servers), 2)

        # get_streams harus reuse cache details tanpa fetch ulang detail_url atau tab2_url
        streams = prov.get_streams(detail_url)
        urls = {s.url for s in streams}
        self.assertIn("https://cdn.example/a_720p.m3u8", urls)
        self.assertIn("https://cdn.example/b_1080p.mp4", urls)
        self.assertTrue(prov.extractor.use_playwright)

        detail_fetches = sum(1 for _, u in http.requests_log if u == detail_url)
        tab2_fetches = sum(1 for _, u in http.requests_log if u == tab2_url)
        self.assertEqual(detail_fetches, 1)
        self.assertEqual(tab2_fetches, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
