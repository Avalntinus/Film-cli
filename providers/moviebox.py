"""Provider MovieBox (JSON REST API) — film & serial Indonesia, Barat, Korea, China, Anime + sub-Indo."""

from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

from cache import TTLCache
from providers.base import (
    BaseProvider,
    DebugLogger,
    EmbedServer,
    EpisodeItem,
    HttpClient,
    MovieDetails,
    MovieItem,
    StreamSource,
    SubtitleTrack,
)
from providers.embed_extractor import sort_subtitles


class MovieBoxProvider(BaseProvider):
    """Adapter Python untuk API MovieBox (themoviebox.org / h5-api & h5.aoneroom.com)."""

    name = "moviebox"
    main_url = "https://themoviebox.org"
    api_base = "https://h5-api.aoneroom.com"
    play_api_base = "https://h5.aoneroom.com"
    play_referer_origin = "https://123movienow.cc"

    def __init__(
        self,
        http: HttpClient,
        *,
        preferred_sub_langs: list[str] | None = None,
        debug: DebugLogger | None = None,
    ) -> None:
        super().__init__(http, debug=debug)
        self.preferred_sub_langs = preferred_sub_langs or [
            "id",
            "ind",
            "indonesia",
            "indonesian",
        ]
        self._bearer_token: str | None = None
        self._detail_raw_cache: TTLCache[str, dict[str, Any]] = TTLCache(
            ttl_seconds=300.0, max_size=96
        )
        self._details_cache: TTLCache[str, MovieDetails] = TTLCache(
            ttl_seconds=300.0, max_size=96
        )

    def clear_cache(self) -> None:
        self._detail_raw_cache.clear()
        self._details_cache.clear()

    @staticmethod
    def _client_time_token() -> str:
        ts = int(time.time())
        rev = str(ts)[::-1]
        md5_hex = hashlib.md5(rev.encode("utf-8")).hexdigest()
        return f"{ts},{md5_hex}"

    def _base_headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json",
            "X-Client-Info": '{"timezone":"Asia/Jakarta"}',
            "X-Request-Lang": "en",
        }

    def _get_bearer_token(self) -> str:
        if self._bearer_token:
            return self._bearer_token
        headers = self._base_headers()
        headers["Authorization"] = ""
        headers["X-Client-Token"] = self._client_time_token()
        resp = self.http.get(
            f"{self.api_base}/wefeed-h5api-bff/home?host=themoviebox.org",
            referer=f"{self.main_url}/",
            headers=headers,
            timeout=12,
        )
        x_user = resp.headers.get("x-user", "")
        if x_user:
            try:
                tok = str(json.loads(x_user).get("token") or "")
                if tok:
                    self._bearer_token = tok
            except json.JSONDecodeError:
                pass
        return self._bearer_token or ""

    def _api_get(self, path: str) -> dict[str, Any]:
        headers = self._base_headers()
        headers["Authorization"] = ""
        headers["X-Client-Token"] = self._client_time_token()
        resp = self.http.get(
            f"{self.api_base}{path}",
            referer=f"{self.main_url}/",
            headers=headers,
            timeout=12,
        )
        if resp.status_code >= 400 or not resp.text.strip():
            return {}
        try:
            data = json.loads(resp.text)
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            return {}

    @staticmethod
    def _detail_path_from_url(url: str) -> str:
        clean = url.split("?", 1)[0].rstrip("/")
        return clean.rsplit("/", 1)[-1]

    @staticmethod
    def _to_int(val: Any) -> int | None:
        try:
            return int(float(val))
        except (TypeError, ValueError):
            return None

    _CATALOG_RANKINGS: dict[str, str] = {
        "trending": "872031290915189720",
        "latest": "4019055174353407000",
        "indonesia": "6528093688173053896",
        "horror_id": "5848753831881965888",
        "series": "4380734070238626200",
        "anime": "8617025562613270856",
    }

    def _parse_subject_items(self, items_raw: list[Any]) -> list[MovieItem]:
        results: list[MovieItem] = []
        seen: set[str] = set()
        for item in items_raw:
            if not isinstance(item, dict):
                continue
            detail_path = str(item.get("detailPath") or "").strip()
            title = str(item.get("title") or "").strip()
            if not detail_path or not title or detail_path in seen:
                continue
            seen.add(detail_path)

            year = str(item.get("releaseDate") or "")[:4]
            if not year.isdigit():
                year = ""
            rating_val = item.get("imdbRatingValue")
            rating = str(rating_val) if rating_val not in (None, "", "0", 0) else ""
            stype = self._to_int(item.get("subjectType"))
            quality = "Series" if stype in (2, 3) else "HD"
            cover = item.get("cover") if isinstance(item.get("cover"), dict) else {}
            poster = str(cover.get("url") or "")
            has_res = item.get("hasResource")
            subs_str = str(item.get("subtitles") or "")
            has_indo = "indonesia" in subs_str.lower() or "indonesian" in subs_str.lower()
            if has_res is False:
                playability = "low"
                playability_note = "Belum ada resource (kemungkinan belum rilis)"
            elif has_res is True:
                playability = "high"
                playability_note = (
                    "Siap diputar (API langsung • Sub Indo)"
                    if has_indo
                    else "Siap diputar (API langsung)"
                )
            else:
                playability = "high"
                playability_note = "API langsung MovieBox"

            results.append(
                MovieItem(
                    title=title,
                    url=f"{self.main_url}/moviesDetail/{detail_path}",
                    year=year,
                    quality=quality,
                    rating=rating,
                    poster=poster,
                    provider=self.name,
                    playability=playability,
                    playability_note=playability_note,
                )
            )
        return results

    def get_catalog(self, category: str = "trending", page: int = 1) -> list[MovieItem]:
        ranking_id = self._CATALOG_RANKINGS.get(category, self._CATALOG_RANKINGS["trending"])
        root = self._api_get(
            f"/wefeed-h5api-bff/ranking-list/content?id={ranking_id}&page={page}&perPage=24"
        )
        data = root.get("data") or {}
        raw_list = data.get("subjectList") or data.get("items") or []
        items = self._parse_subject_items(raw_list if isinstance(raw_list, list) else [])
        self.debug.log("MOVIEBOX", f"Katalog '{category}' -> {len(items)} film")
        return items

    _GENRE_ALIASES: dict[str, str] = {
        "action": "Action",
        "aksi": "Action",
        "comedy": "Comedy",
        "komedi": "Comedy",
        "horror": "Horror",
        "horor": "Horror",
        "drama": "Drama",
        "romance": "Romance",
        "romantis": "Romance",
        "thriller": "Thriller",
        "sci-fi": "Sci-Fi",
        "scifi": "Sci-Fi",
        "animation": "Animation",
        "animasi": "Animation",
        "anime": "Anime",
        "adventure": "Adventure",
        "petualangan": "Adventure",
        "crime": "Crime",
        "kriminal": "Crime",
        "fantasy": "Fantasy",
        "fantasi": "Fantasy",
        "mystery": "Mystery",
        "misteri": "Mystery",
    }

    def get_by_genre(
        self, genre: str, *, country: str = "All", page: int = 1
    ) -> list[MovieItem]:
        norm = self._GENRE_ALIASES.get(genre.strip().lower(), genre.strip().title())
        headers = self._base_headers()
        headers["Authorization"] = ""
        headers["X-Client-Token"] = self._client_time_token()
        resp = self.http.post_json(
            f"{self.api_base}/wefeed-h5api-bff/subject/filter",
            payload={
                "tabId": 2,
                "classify": "All",
                "country": country or "All",
                "genre": norm,
                "sort": "Hottest",
                "year": "All",
                "page": page,
                "perPage": 24,
            },
            referer=f"{self.main_url}/",
            headers=headers,
            timeout=12,
        )
        if resp.status_code >= 400 or not resp.text.strip():
            return []
        try:
            root = json.loads(resp.text)
        except json.JSONDecodeError:
            return []
        data = root.get("data") or {}
        raw_list = data.get("items") or data.get("subjectList") or []
        items = self._parse_subject_items(raw_list if isinstance(raw_list, list) else [])
        self.debug.log("MOVIEBOX", f"Genre '{norm}' (country={country}) -> {len(items)} film")
        return items

    def search(self, query: str, page: int = 1) -> list[MovieItem]:
        token = self._get_bearer_token()
        if not token:
            self.debug.log("MOVIEBOX", "Gagal mendapatkan bearer token dari /home")
            return []

        headers = self._base_headers()
        headers["Authorization"] = f"Bearer {token}"

        resp = self.http.post_json(
            f"{self.api_base}/wefeed-h5api-bff/subject/search",
            payload={
                "keyword": query.strip(),
                "page": max(1, page),
                "perPage": 24,
                "subjectType": 0,
            },
            referer=f"{self.main_url}/",
            headers=headers,
            timeout=12,
        )
        if resp.status_code >= 400 or not resp.text.strip():
            return []

        try:
            root = json.loads(resp.text)
        except json.JSONDecodeError:
            return []

        items_raw = (root.get("data") or {}).get("items") or []
        results = self._parse_subject_items(items_raw if isinstance(items_raw, list) else [])
        self.debug.log("MOVIEBOX", f"Pencarian '{query}' (page={page}) -> {len(results)} hasil")
        return results

    def _fetch_detail_data(self, detail_path: str) -> dict[str, Any]:
        cached = self._detail_raw_cache.get(detail_path)
        if cached is not None:
            return cached

        root = self._api_get(f"/wefeed-h5api-bff/detail?detailPath={detail_path}")
        data = root.get("data")
        if isinstance(data, dict) and isinstance(data.get("subject"), dict):
            self._detail_raw_cache.set(detail_path, data)
            return data

        try:
            resp = self.http.get(
                f"{self.play_api_base}/wefeed-h5-bff/web/subject/detail?detailPath={detail_path}",
                referer=f"{self.play_referer_origin}/",
                headers=self._base_headers(),
                timeout=12,
            )
            if resp.status_code < 400 and resp.text.strip():
                fb = json.loads(resp.text).get("data")
                if isinstance(fb, dict) and isinstance(fb.get("subject"), dict):
                    self._detail_raw_cache.set(detail_path, fb)
                    return fb
        except Exception:
            pass
        return {}

    def get_details(self, url: str) -> MovieDetails:
        cached = self._details_cache.get(url)
        if cached is not None:
            return cached

        detail_path = self._detail_path_from_url(url)
        data = self._fetch_detail_data(detail_path)
        subject = data.get("subject") or {}
        resource = data.get("resource") or {}

        title = str(subject.get("title") or detail_path)
        subject_id = str(subject.get("subjectId") or "")
        year = str(subject.get("releaseDate") or "")[:4]
        if not year.isdigit():
            year = ""
        rating = str(subject.get("imdbRatingValue") or "")
        synopsis = str(subject.get("description") or "")
        cover = subject.get("cover") if isinstance(subject.get("cover"), dict) else {}
        poster = str(cover.get("url") or "")
        genres_raw = str(subject.get("genre") or "")
        genres = [g.strip() for g in genres_raw.split(",") if g.strip()]

        dubs = [d for d in (subject.get("dubs") or []) if isinstance(d, dict)]
        seasons = [s for s in (resource.get("seasons") or []) if isinstance(s, dict)]
        is_series = bool(seasons) and (self._to_int(seasons[0].get("maxEp")) or 0) > 1

        episodes: list[EpisodeItem] = []
        if is_series and "ep=" not in url:
            primary_dub = next(
                (d for d in dubs if self._to_int(d.get("type")) in (0, 5)),
                dubs[0] if dubs else None,
            )
            dub_sid = str((primary_dub or {}).get("subjectId") or subject_id)
            for season in seasons:
                s_num = self._to_int(season.get("se"))
                if s_num is None:
                    continue
                all_ep = str(season.get("allEp") or "").strip()
                if all_ep:
                    ep_nums = [
                        int(x.strip())
                        for x in all_ep.split(",")
                        if x.strip().isdigit()
                    ]
                else:
                    max_ep = self._to_int(season.get("maxEp")) or 0
                    ep_nums = list(range(1, max_ep + 1))

                for ep in ep_nums:
                    ep_url = (
                        f"{self.main_url}/moviesDetail/{detail_path}"
                        f"?sid={dub_sid}&se={s_num}&ep={ep}"
                    )
                    episodes.append(
                        EpisodeItem(
                            title=f"Episode {ep}",
                            url=ep_url,
                            season=s_num,
                            episode=ep,
                        )
                    )

        servers: list[EmbedServer] = []
        if not episodes:
            servers.append(EmbedServer(name="MovieBox API", url=url))

        has_res = subject.get("hasResource")
        subs_str = str(subject.get("subtitles") or "")
        has_indo = "indonesia" in subs_str.lower()
        if has_res is False:
            playability = "low"
            playability_note = "Belum ada resource di MovieBox (akan coba failover otomatis)"
        else:
            playability = "high"
            playability_note = (
                "Peluang tinggi • API langsung + Sub Indo"
                if has_indo
                else "Peluang tinggi • API langsung MovieBox"
            )

        details = MovieDetails(
            title=title,
            url=url,
            year=year,
            rating=rating,
            synopsis=synopsis,
            poster=poster,
            genres=genres,
            servers=servers,
            episodes=episodes,
            playability=playability,
            playability_note=playability_note,
        )
        if subject:
            self._details_cache.set(url, details)
        return details

    def _fetch_captions(
        self,
        stream_id: str,
        dub_id: str,
        detail_path: str,
        headers: dict[str, str],
    ) -> list[SubtitleTrack]:
        if not stream_id:
            return []
        try:
            resp = self.http.get(
                f"{self.play_api_base}/wefeed-h5-bff/web/subject/caption"
                f"?format=MP4&id={stream_id}&subjectId={dub_id}&detail_path={detail_path}",
                referer=headers.get("Referer", f"{self.play_referer_origin}/"),
                headers={k: v for k, v in headers.items() if k.lower() != "referer"},
                timeout=10,
            )
            if resp.status_code >= 400 or not resp.text.strip():
                return []
            root = json.loads(resp.text)
            captions = (root.get("data") or {}).get("captions") or []
        except Exception as exc:
            self.debug.log("MOVIEBOX", f"Gagal mengambil subtitle: {exc}")
            return []

        tracks: list[SubtitleTrack] = []
        for cap in captions:
            if not isinstance(cap, dict):
                continue
            cap_url = str(cap.get("url") or "").strip()
            if not cap_url.startswith("http"):
                continue
            lan_name = str(cap.get("lanName") or cap.get("lan") or "Subtitle").strip()
            lan_code = str(cap.get("lan") or lan_name).strip().lower()
            if "ind" in lan_name.lower() or lan_code in ("id", "in", "ind"):
                lan_code = "id"
            tracks.append(SubtitleTrack(url=cap_url, language=lan_code, label=lan_name))

        return sort_subtitles(tracks, self.preferred_sub_langs)

    @staticmethod
    def _is_dummy_blocker_url(url: str) -> bool:
        # MovieBox kadang mengembalikan klip dummy 22 detik di macdn.aoneroom.com/other/ saat endpoint ditolak
        return "macdn.aoneroom.com/other/" in url.lower()

    def get_streams(self, url: str) -> list[StreamSource]:
        detail_path = self._detail_path_from_url(url)
        qs = parse_qs(urlparse(url).query)
        sid = (qs.get("sid") or qs.get("id") or [""])[0]
        se = (qs.get("se") or qs.get("detailSe") or ["0"])[0]
        ep = (qs.get("ep") or qs.get("detailEp") or ["0"])[0]

        det_data = self._fetch_detail_data(detail_path)
        det_subject = det_data.get("subject") or {}
        det_resource = det_data.get("resource") or {}

        subject_id = sid or str(det_subject.get("subjectId") or "")
        if not subject_id:
            return []

        if se == "0" and ep == "0":
            seasons = [s for s in (det_resource.get("seasons") or []) if isinstance(s, dict)]
            if seasons:
                first_se = self._to_int(seasons[0].get("se")) or 0
                first_max = self._to_int(seasons[0].get("maxEp")) or 0
                if first_se >= 1:
                    se = str(first_se)
                    ep = "1" if first_max >= 1 else "0"

        dubs = [d for d in (det_subject.get("dubs") or []) if isinstance(d, dict)]
        if not dubs:
            dubs = [{"subjectId": subject_id, "lanName": "Original"}]
        else:
            dubs.sort(
                key=lambda d: (
                    0
                    if "original" in str(d.get("lanName", "")).lower()
                    else (1 if "ind" in str(d.get("lanName", "")).lower() else 2)
                )
            )

        results: list[StreamSource] = []
        seen_urls: set[str] = set()

        for dub in dubs[:2]:
            dub_id = str(dub.get("subjectId") or "")
            dub_name = str(dub.get("lanName") or "Original")
            if not dub_id:
                continue

            configs = [(se, ep)]
            if (se, ep) == ("0", "0"):
                configs.append(("1", "1"))
            else:
                configs.append(("0", "0"))

            for cur_se, cur_ep in configs:
                spa_referer = (
                    f"{self.play_referer_origin}/spa/videoPlayPage/movies/{detail_path}"
                    f"?id={dub_id}&type=/movie/detail&detailSe={cur_se}&detailEp={cur_ep}&lang=en"
                )
                req_headers = {
                    "Accept": "application/json",
                    "X-Client-Info": '{"timezone":"Asia/Jakarta"}',
                    "X-Vip-Restrict": "0",
                    "Referer": spa_referer,
                }
                resp = self.http.get(
                    f"{self.play_api_base}/wefeed-h5-bff/web/subject/play"
                    f"?subjectId={dub_id}&se={cur_se}&ep={cur_ep}"
                    f"&detail_path={detail_path}",
                    referer=spa_referer,
                    headers={k: v for k, v in req_headers.items() if k != "Referer"},
                    timeout=12,
                )
                if resp.status_code >= 400 or not resp.text.strip():
                    continue
                try:
                    play_root = json.loads(resp.text)
                except json.JSONDecodeError:
                    continue

                play_data = play_root.get("data") or {}
                if not play_data.get("hasResource"):
                    continue

                raw_all = [
                    item
                    for item in (
                        list(play_data.get("streams") or [])
                        + list(play_data.get("hls") or [])
                        + list(play_data.get("dash") or [])
                    )
                    if isinstance(item, dict)
                    and not self._is_dummy_blocker_url(str(item.get("url") or ""))
                ]
                if not raw_all:
                    continue

                first_stream_id = next(
                    (str(item.get("id")) for item in raw_all if item.get("id")),
                    "",
                )
                captions = self._fetch_captions(first_stream_id, dub_id, detail_path, req_headers)

                for item in raw_all:
                    stream_url = str(item.get("url") or "").strip()
                    if not stream_url.startswith("http") or stream_url in seen_urls:
                        continue
                    seen_urls.add(stream_url)

                    res = str(item.get("resolutions") or "").strip()
                    if res.isdigit():
                        quality = f"{res}p"
                    else:
                        qm = re.search(r"(2160|1080|720|480|360)", f"{res} {stream_url}")
                        quality = f"{qm.group(1)}p" if qm else "auto"

                    stype = "hls" if ".m3u8" in stream_url.lower() else "mp4"
                    label = f"MovieBox ({dub_name})" if len(dubs) > 1 else "MovieBox"
                    results.append(
                        StreamSource(
                            url=stream_url,
                            quality=quality,
                            server_name=label,
                            stream_type=stype,
                            referer=f"{self.play_referer_origin}/",
                            user_agent=self.http.user_agent,
                            headers={"Origin": self.play_referer_origin},
                            subtitles=list(captions),
                        )
                    )
                    self.debug.log(
                        "MOVIEBOX",
                        f"Stream [{quality}|{stype}] {stream_url[:80]} (subs={len(captions)})",
                    )

                if results:
                    break

        return results
