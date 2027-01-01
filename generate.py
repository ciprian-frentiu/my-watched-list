#!/usr/bin/env python3
"""
Trakt.tv Watched Movies & TV Shows Shareable Page Generator.

Fetches watched movies, watched/in-progress TV shows, and optional personal ratings
from the Trakt API v2 and generates a self-contained, interactive static HTML page
ready for GitHub Pages (with auto-updates via GitHub Actions) or local viewing.

Zero external dependencies — uses only the Python 3 standard library.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime as dt
import html
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

TRAKT_API_BASE = "https://api.trakt.tv"
TMDB_API_BASE = "https://api.themoviedb.org/3"
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p/w342"
USER_AGENT = "ShareMoviesAndTVShows/1.0 (https://github.com)"
DEFAULT_REDIRECT_URI = "urn:ietf:wg:oauth:2.0:oob"
TOKENS_FILENAME = ".trakt_tokens.json"

JUSTWATCH_REGIONS: Dict[str, Tuple[str, str]] = {
    "ro": ("Romania", "search"),
    "us": ("United States", "search"),
    "uk": ("United Kingdom", "search"),
    "de": ("Germany", "search"),
    "fr": ("France", "search"),
    "es": ("Spain", "search"),
    "it": ("Italy", "search"),
    "ca": ("Canada", "search"),
    "au": ("Australia", "search"),
    "nl": ("Netherlands", "search"),
}


def load_dotenv(env_path: Path) -> None:
    """Load key=value pairs from a local .env file without overriding existing env vars."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def http_get_json(
    url: str,
    headers: Dict[str, str],
    timeout: int = 30,
    max_retries: int = 3,
) -> Tuple[Any, Dict[str, str]]:
    """Perform an HTTP GET request returning (parsed_json, response_headers)."""
    last_err: Optional[Exception] = None
    for attempt in range(1, max_retries + 1):
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8")
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                data = json.loads(body) if body.strip() else None
                return data, resp_headers
        except urllib.error.HTTPError as exc:
            last_err = exc
            if exc.code == 429:
                retry_after = int(exc.headers.get("Retry-After", "2") or "2")
                time.sleep(min(retry_after, 15))
                continue
            if exc.code >= 500 and attempt < max_retries:
                time.sleep(1.5 * attempt)
                continue
            raise
        except urllib.error.URLError as exc:
            last_err = exc
            if attempt < max_retries:
                time.sleep(1.5 * attempt)
                continue
            raise
    assert last_err is not None
    raise last_err


def http_post_json(
    url: str,
    payload: Dict[str, Any],
    headers: Dict[str, str],
    timeout: int = 30,
) -> Tuple[Any, Dict[str, str]]:
    """Perform an HTTP POST with JSON body returning (parsed_json, response_headers)."""
    body_bytes = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body_bytes, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8")
        resp_headers = {k.lower(): v for k, v in resp.headers.items()}
        data = json.loads(body) if body.strip() else None
        return data, resp_headers


def load_saved_tokens(tokens_path: Path) -> Dict[str, Any]:
    if not tokens_path.is_file():
        return {}
    try:
        data = json.loads(tokens_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_tokens(tokens_path: Path, token_data: Dict[str, Any]) -> None:
    payload = {
        "access_token": token_data.get("access_token", ""),
        "refresh_token": token_data.get("refresh_token", ""),
        "expires_in": int(token_data.get("expires_in") or 86400),
        "created_at": int(token_data.get("created_at") or time.time()),
    }
    tokens_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def refresh_oauth_token(
    client_id: str,
    refresh_token: str,
    client_secret: Optional[str] = None,
    redirect_uri: str = DEFAULT_REDIRECT_URI,
) -> Dict[str, Any]:
    """Exchange a Trakt refresh_token for a new access_token + refresh_token."""
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    body: Dict[str, Any] = {
        "refresh_token": refresh_token,
        "client_id": client_id,
        "grant_type": "refresh_token",
    }
    if client_secret:
        body["client_secret"] = client_secret
        body["redirect_uri"] = redirect_uri

    data, _ = http_post_json(
        f"{TRAKT_API_BASE}/oauth/token",
        body,
        headers=headers,
    )
    if not isinstance(data, dict) or not data.get("access_token"):
        raise RuntimeError("Trakt token refresh response did not contain an access_token.")
    if not data.get("created_at"):
        data["created_at"] = int(time.time())
    return data


def run_device_login(
    client_id: str,
    tokens_path: Path,
    client_secret: Optional[str] = None,
) -> Dict[str, Any]:
    """Run Trakt OAuth Device Code Flow interactively and save tokens locally."""
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    code_data, _ = http_post_json(
        f"{TRAKT_API_BASE}/oauth/device/code",
        {"client_id": client_id},
        headers=headers,
    )
    device_code = code_data["device_code"]
    user_code = code_data["user_code"]
    verification_url = code_data.get("verification_url") or "https://auth.trakt.tv/activate"
    interval = max(2, int(code_data.get("interval") or 5))
    expires_in = int(code_data.get("expires_in") or 600)

    print("\n" + "=" * 62)
    print("  TRAKT DEVICE LOGIN")
    print("=" * 62)
    print(f"  1. Open:  {verification_url}")
    print(f"  2. Enter: {user_code}")
    print("  3. Click 'Yes' to authorize your watchlist script.")
    print("=" * 62 + "\n")

    try:
        webbrowser.open(verification_url)
    except Exception:
        pass

    deadline = time.time() + expires_in
    print("Waiting for authorization in your browser...", flush=True)
    while time.time() < deadline:
        time.sleep(interval)
        token_payload: Dict[str, Any] = {
            "code": device_code,
            "client_id": client_id,
        }
        if client_secret:
            token_payload["client_secret"] = client_secret
        try:
            token_data, _ = http_post_json(
                f"{TRAKT_API_BASE}/oauth/device/token",
                token_payload,
                headers=headers,
            )
            if isinstance(token_data, dict) and token_data.get("access_token"):
                if not token_data.get("created_at"):
                    token_data["created_at"] = int(time.time())
                save_tokens(tokens_path, token_data)
                print(f"[OK] Trakt login successful! Tokens saved to {tokens_path.name}\n")
                return token_data
        except urllib.error.HTTPError as exc:
            if exc.code == 400:
                # Pending user authorization
                continue
            if exc.code == 429:
                interval += 2
                continue
            if exc.code == 404:
                raise RuntimeError("Invalid device code from Trakt. Please try again.") from exc
            if exc.code == 409:
                raise RuntimeError("Device code was already used. Please try again.") from exc
            if exc.code == 410:
                raise RuntimeError("Device code expired before authorization. Please try again.") from exc
            if exc.code == 418:
                raise RuntimeError("Authorization was denied in Trakt.") from exc
            raise

    raise RuntimeError("Timed out waiting for Trakt device authorization.")


class TraktClient:
    """Minimal Trakt API v2 client using Python's standard library."""

    def __init__(self, client_id: str, access_token: Optional[str] = None) -> None:
        self.client_id = client_id.strip()
        self.access_token = access_token.strip() if access_token else None
        self.visitor_depth_cap: Optional[int] = None

    def _headers(self) -> Dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
            "trakt-api-version": "2",
            "trakt-api-key": self.client_id,
        }
        if self.access_token:
            headers["Authorization"] = f"Bearer {self.access_token}"
        return headers

    def get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Tuple[Any, Dict[str, str]]:
        url = f"{TRAKT_API_BASE}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        data, headers = http_get_json(url, self._headers())
        vd = headers.get("x-visitor-depth")
        if vd and vd.isdigit():
            self.visitor_depth_cap = int(vd)
        return data, headers

    def get_all_pages(self, path: str, params: Optional[Dict[str, Any]] = None) -> List[Any]:
        """Fetch an endpoint, following X-Pagination-Page-Count if Trakt paginates it."""
        base_params = dict(params or {})
        data, headers = self.get(path, base_params)
        if not isinstance(data, list):
            return []
        results = list(data)
        try:
            page_count = int(headers.get("x-pagination-page-count", "1"))
        except ValueError:
            page_count = 1

        if page_count > 1:
            limit = headers.get("x-pagination-limit")
            for page in range(2, page_count + 1):
                page_params = dict(base_params)
                page_params["page"] = page
                if limit:
                    page_params["limit"] = limit
                chunk, _ = self.get(path, page_params)
                if isinstance(chunk, list):
                    results.extend(chunk)
        return results

    def fetch_profile(self, username: str) -> Dict[str, Any]:
        target = "me" if self.access_token else urllib.parse.quote(username, safe="")
        try:
            data, _ = self.get(f"/users/{target}", {"extended": "full"})
            return data if isinstance(data, dict) else {}
        except urllib.error.HTTPError:
            return {}

    def fetch_watched_movies(self, username: str) -> List[Dict[str, Any]]:
        if self.access_token:
            return self.get_all_pages("/sync/watched/movies", {"extended": "full", "page": 1, "limit": 250})
        slug = urllib.parse.quote(username, safe="")
        return self.get_all_pages(f"/users/{slug}/watched/movies", {"extended": "full", "page": 1, "limit": 100})

    def fetch_watched_shows(self, username: str) -> List[Dict[str, Any]]:
        if self.access_token:
            return self.get_all_pages("/sync/watched/shows", {"extended": "full", "page": 1, "limit": 250})
        slug = urllib.parse.quote(username, safe="")
        return self.get_all_pages(f"/users/{slug}/watched/shows", {"extended": "full", "page": 1, "limit": 100})

    def fetch_ratings(self, username: str, media_type: str) -> Dict[int, int]:
        """Return mapping {trakt_id: user_rating (1..10)}."""
        target = "me" if self.access_token else urllib.parse.quote(username, safe="")
        try:
            items = self.get_all_pages(f"/users/{target}/ratings/{media_type}", {"page": 1, "limit": 250})
        except urllib.error.HTTPError:
            return {}
        ratings: Dict[int, int] = {}
        singular = "movie" if media_type == "movies" else "show"
        for entry in items:
            media = entry.get(singular) or {}
            trakt_id = (media.get("ids") or {}).get("trakt")
            rating = entry.get("rating")
            if isinstance(trakt_id, int) and isinstance(rating, int):
                ratings[trakt_id] = rating
        return ratings


VALID_VIEWS = ("table", "table_img", "card_row", "cards")


def normalize_default_view(raw_value: Optional[str]) -> str:
    val = (raw_value or "table").strip().lower().replace("-", "_").replace(" ", "_")
    if val in ("table",):
        return "table"
    if val in ("table_img", "table_image", "table_pic", "table_picture", "table_poster", "table_posters"):
        return "table_img"
    if val in ("card_row", "single_card", "card_single", "one_card", "row", "list"):
        return "card_row"
    if val in ("cards", "card", "grid"):
        return "cards"
    return "table"


def fetch_tmdb_poster(tmdb_id: Optional[int], media_type: str, tmdb_api_key: str) -> Optional[str]:
    """Optionally fetch a poster URL from TMDB (supports both v3 API keys and v4 Bearer tokens)."""
    if not tmdb_id or not tmdb_api_key:
        return None
    endpoint = "movie" if media_type == "movie" else "tv"
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if tmdb_api_key.startswith("eyJ") and "." in tmdb_api_key:
        url = f"{TMDB_API_BASE}/{endpoint}/{tmdb_id}"
        headers["Authorization"] = f"Bearer {tmdb_api_key}"
    else:
        url = f"{TMDB_API_BASE}/{endpoint}/{tmdb_id}?{urllib.parse.urlencode({'api_key': tmdb_api_key})}"
    try:
        data, _ = http_get_json(url, headers, timeout=12, max_retries=2)
        poster_path = (data or {}).get("poster_path")
        if poster_path:
            return f"{TMDB_IMAGE_BASE}{poster_path}"
    except Exception:
        return None
    return None


def populate_tmdb_posters(items: List[Dict[str, Any]], tmdb_api_key: str) -> int:
    """Concurrently fetch TMDB poster URLs for all items with a tmdb ID. Returns count fetched."""
    targets = [
        item for item in items
        if (item.get("ids") or {}).get("tmdb") and not item.get("poster")
    ]
    if not targets:
        return 0

    fetched = 0
    with ThreadPoolExecutor(max_workers=8) as pool:
        future_map = {
            pool.submit(
                fetch_tmdb_poster,
                (item.get("ids") or {}).get("tmdb"),
                item.get("type", "movie"),
                tmdb_api_key,
            ): item
            for item in targets
        }
        for future in as_completed(future_map):
            item = future_map[future]
            try:
                poster_url = future.result()
                if poster_url:
                    item["poster"] = poster_url
                    fetched += 1
            except Exception:
                pass
    return fetched


def build_links(title: str, year: Optional[int], media_type: str, ids: Dict[str, Any], jw_country: str) -> Dict[str, str]:
    """Build IMDb, Trakt.tv, JustWatch, and Rotten Tomatoes URLs."""
    imdb_id = ids.get("imdb")
    trakt_slug = ids.get("slug") or ids.get("trakt")
    query_title = f"{title} {year}" if year else title
    encoded_title = urllib.parse.quote_plus(title)
    encoded_query = urllib.parse.quote_plus(query_title)

    if imdb_id:
        imdb_url = f"https://www.imdb.com/title/{urllib.parse.quote(str(imdb_id), safe='')}/"
    else:
        imdb_url = f"https://www.imdb.com/find/?q={encoded_query}"

    trakt_section = "movies" if media_type == "movie" else "shows"
    if trakt_slug:
        trakt_url = f"https://trakt.tv/{trakt_section}/{urllib.parse.quote(str(trakt_slug), safe='')}"
    else:
        trakt_url = f"https://trakt.tv/search?query={encoded_title}"

    country_code = jw_country.lower() if jw_country.lower() in JUSTWATCH_REGIONS else "us"
    _, search_segment = JUSTWATCH_REGIONS[country_code]
    justwatch_url = f"https://www.justwatch.com/{country_code}/{search_segment}?q={encoded_title}"

    rotten_tomatoes_url = f"https://www.rottentomatoes.com/search?search={encoded_title}"

    return {
        "imdb": imdb_url,
        "trakt": trakt_url,
        "justwatch": justwatch_url,
        "rotten_tomatoes": rotten_tomatoes_url,
    }


def normalize_movies(
    raw_movies: List[Dict[str, Any]],
    user_ratings: Dict[int, int],
    jw_country: str,
    tmdb_api_key: Optional[str] = None,
) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for entry in raw_movies:
        movie = entry.get("movie") or {}
        ids = movie.get("ids") or {}
        title = movie.get("title") or "Untitled Movie"
        year = movie.get("year")
        trakt_id = ids.get("trakt")
        tmdb_id = ids.get("tmdb")
        rating = movie.get("rating")
        trakt_score = round(float(rating), 1) if isinstance(rating, (int, float)) and rating > 0 else None
        runtime = movie.get("runtime") if isinstance(movie.get("runtime"), int) else None
        plays = int(entry.get("plays") or 1)

        poster = None

        items.append(
            {
                "type": "movie",
                "status": "watched",
                "status_label": "Watched",
                "title": title,
                "year": year,
                "overview": movie.get("overview") or "",
                "genres": [g.title() for g in (movie.get("genres") or []) if isinstance(g, str)],
                "runtime": runtime,
                "network": None,
                "show_state": None,
                "plays": plays,
                "watched_episodes": None,
                "aired_episodes": None,
                "progress_pct": 100,
                "last_episode": None,
                "seasons_watched": None,
                "last_watched_at": entry.get("last_watched_at") or "",
                "user_rating": user_ratings.get(trakt_id) if isinstance(trakt_id, int) else None,
                "trakt_rating": trakt_score,
                "ids": {
                    "trakt": trakt_id,
                    "slug": ids.get("slug"),
                    "imdb": ids.get("imdb"),
                    "tmdb": tmdb_id,
                },
                "links": build_links(title, year, "movie", ids, jw_country),
                "poster": poster,
            }
        )
    items.sort(key=lambda x: x.get("last_watched_at") or "", reverse=True)
    return items


def normalize_shows(
    raw_shows: List[Dict[str, Any]],
    user_ratings: Dict[int, int],
    jw_country: str,
    tmdb_api_key: Optional[str] = None,
) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for entry in raw_shows:
        show = entry.get("show") or {}
        ids = show.get("ids") or {}
        title = show.get("title") or "Untitled Show"
        year = show.get("year")
        trakt_id = ids.get("trakt")
        tmdb_id = ids.get("tmdb")
        rating = show.get("rating")
        trakt_score = round(float(rating), 1) if isinstance(rating, (int, float)) and rating > 0 else None
        runtime = show.get("runtime") if isinstance(show.get("runtime"), int) else None
        aired_episodes = show.get("aired_episodes") if isinstance(show.get("aired_episodes"), int) else 0
        show_state = (show.get("status") or "").lower().strip()

        seasons = entry.get("seasons") or []
        watched_episodes = 0
        seasons_watched = 0
        highest_season = 0
        highest_ep = 0

        for season in seasons:
            s_num = season.get("number")
            eps = season.get("episodes") or []
            if not isinstance(s_num, int) or s_num <= 0 or not eps:
                continue
            seasons_watched += 1
            watched_episodes += len(eps)
            ep_nums = [e.get("number") for e in eps if isinstance(e.get("number"), int)]
            if ep_nums:
                max_ep = max(ep_nums)
                if s_num > highest_season or (s_num == highest_season and max_ep > highest_ep):
                    highest_season = s_num
                    highest_ep = max_ep

        # Fallback if Trakt ever omits seasons array
        if not seasons and isinstance(entry.get("plays"), int):
            watched_episodes = min(entry["plays"], aired_episodes) if aired_episodes > 0 else entry["plays"]

        last_episode = f"S{highest_season:02d}E{highest_ep:02d}" if highest_season > 0 else None

        if aired_episodes > 0:
            progress_pct = min(100, round((watched_episodes / aired_episodes) * 100))
            is_complete = watched_episodes >= aired_episodes
        else:
            progress_pct = 100 if watched_episodes > 0 else 0
            is_complete = watched_episodes > 0

        is_returning = show_state in ("returning series", "in production", "planned")
        if is_complete:
            status = "completed"
            status_label = "Caught Up" if is_returning else "Completed"
        else:
            status = "in_progress"
            status_label = "In Progress"

        poster = None

        items.append(
            {
                "type": "show",
                "status": status,
                "status_label": status_label,
                "title": title,
                "year": year,
                "overview": show.get("overview") or "",
                "genres": [g.title() for g in (show.get("genres") or []) if isinstance(g, str)],
                "runtime": runtime,
                "network": show.get("network") or None,
                "show_state": show_state or None,
                "plays": int(entry.get("plays") or watched_episodes),
                "watched_episodes": watched_episodes,
                "aired_episodes": max(aired_episodes, watched_episodes) if aired_episodes > 0 else watched_episodes,
                "progress_pct": progress_pct,
                "last_episode": last_episode,
                "seasons_watched": seasons_watched,
                "last_watched_at": entry.get("last_watched_at") or "",
                "user_rating": user_ratings.get(trakt_id) if isinstance(trakt_id, int) else None,
                "trakt_rating": trakt_score,
                "ids": {
                    "trakt": trakt_id,
                    "slug": ids.get("slug"),
                    "imdb": ids.get("imdb"),
                    "tmdb": tmdb_id,
                    "tvdb": ids.get("tvdb"),
                },
                "links": build_links(title, year, "show", ids, jw_country),
                "poster": poster,
            }
        )
    items.sort(key=lambda x: x.get("last_watched_at") or "", reverse=True)
    return items


def build_demo_dataset(jw_country: str, default_view: str = "table") -> Dict[str, Any]:
    """Generate realistic demo data so the page can be previewed before adding API keys."""
    demo_movies = [
        {
            "plays": 2,
            "last_watched_at": "2026-12-28T21:15:00.000Z",
            "movie": {
                "title": "Dune: Part Two",
                "year": 2024,
                "runtime": 166,
                "rating": 8.4,
                "genres": ["science-fiction", "adventure", "drama"],
                "overview": "Follow the mythic journey of Paul Atreides as he unites with Chani and the Fremen while on a path of revenge against the conspirators who destroyed his family.",
                "ids": {"trakt": 540201, "slug": "dune-part-two-2024", "imdb": "tt15239678", "tmdb": 693134},
            },
        },
        {
            "plays": 3,
            "last_watched_at": "2026-12-20T19:40:00.000Z",
            "movie": {
                "title": "Interstellar",
                "year": 2014,
                "runtime": 169,
                "rating": 8.7,
                "genres": ["adventure", "drama", "science-fiction"],
                "overview": "A team of explorers travel through a wormhole in space in an attempt to ensure humanity's survival.",
                "ids": {"trakt": 102156, "slug": "interstellar-2014", "imdb": "tt0816692", "tmdb": 157336},
            },
        },
        {
            "plays": 1,
            "last_watched_at": "2026-12-10T22:00:00.000Z",
            "movie": {
                "title": "Oppenheimer",
                "year": 2023,
                "runtime": 181,
                "rating": 8.2,
                "genres": ["drama", "history"],
                "overview": "The story of J. Robert Oppenheimer's role in the development of the atomic bomb during World War II.",
                "ids": {"trakt": 727319, "slug": "oppenheimer-2023", "imdb": "tt15398776", "tmdb": 872585},
            },
        },
        {
            "plays": 1,
            "last_watched_at": "2026-11-29T20:30:00.000Z",
            "movie": {
                "title": "The Dark Knight",
                "year": 2008,
                "runtime": 152,
                "rating": 8.8,
                "genres": ["action", "crime", "drama"],
                "overview": "Batman raises the stakes in his war on crime with the help of Lt. Jim Gordon and District Attorney Harvey Dent.",
                "ids": {"trakt": 120, "slug": "the-dark-knight-2008", "imdb": "tt0468569", "tmdb": 155},
            },
        },
    ]

    demo_shows = [
        {
            "plays": 62,
            "last_watched_at": "2026-12-25T23:05:00.000Z",
            "show": {
                "title": "Breaking Bad",
                "year": 2008,
                "runtime": 47,
                "rating": 9.2,
                "status": "ended",
                "network": "AMC",
                "aired_episodes": 62,
                "genres": ["drama", "crime", "thriller"],
                "overview": "A chemistry teacher diagnosed with inoperable lung cancer turns to manufacturing and selling methamphetamine to secure his family's future.",
                "ids": {"trakt": 1388, "slug": "breaking-bad", "imdb": "tt0903747", "tmdb": 1396, "tvdb": 81189},
            },
            "seasons": [
                {"number": 1, "episodes": [{"number": i} for i in range(1, 8)]},
                {"number": 2, "episodes": [{"number": i} for i in range(1, 14)]},
                {"number": 3, "episodes": [{"number": i} for i in range(1, 14)]},
                {"number": 4, "episodes": [{"number": i} for i in range(1, 14)]},
                {"number": 5, "episodes": [{"number": i} for i in range(1, 17)]},
            ],
        },
        {
            "plays": 14,
            "last_watched_at": "2026-12-30T21:45:00.000Z",
            "show": {
                "title": "Severance",
                "year": 2022,
                "runtime": 50,
                "rating": 8.6,
                "status": "returning series",
                "network": "Apple TV+",
                "aired_episodes": 19,
                "genres": ["drama", "mystery", "science-fiction"],
                "overview": "Mark leads a team of office workers whose memories have been surgically divided between their work and personal lives.",
                "ids": {"trakt": 158947, "slug": "severance", "imdb": "tt11280740", "tmdb": 95396, "tvdb": 371980},
            },
            "seasons": [
                {"number": 1, "episodes": [{"number": i} for i in range(1, 10)]},
                {"number": 2, "episodes": [{"number": i} for i in range(1, 6)]},
            ],
        },
        {
            "plays": 19,
            "last_watched_at": "2026-12-27T18:20:00.000Z",
            "show": {
                "title": "Silo",
                "year": 2023,
                "runtime": 52,
                "rating": 8.1,
                "status": "returning series",
                "network": "Apple TV+",
                "aired_episodes": 20,
                "genres": ["science-fiction", "drama", "mystery"],
                "overview": "In a ruined and toxic future, thousands live in a giant silo deep underground with strict regulations they believe protect them.",
                "ids": {"trakt": 180770, "slug": "silo", "imdb": "tt14688458", "tmdb": 125988, "tvdb": 403245},
            },
            "seasons": [
                {"number": 1, "episodes": [{"number": i} for i in range(1, 11)]},
                {"number": 2, "episodes": [{"number": i} for i in range(1, 10)]},
            ],
        },
        {
            "plays": 18,
            "last_watched_at": "2026-12-12T20:10:00.000Z",
            "show": {
                "title": "The Last of Us",
                "year": 2023,
                "runtime": 56,
                "rating": 8.5,
                "status": "returning series",
                "network": "HBO",
                "aired_episodes": 16,
                "genres": ["drama", "action", "science-fiction"],
                "overview": "Twenty years after modern civilization has been destroyed, Joel is hired to smuggle Ellie out of an oppressive quarantine zone.",
                "ids": {"trakt": 1589471, "slug": "the-last-of-us", "imdb": "tt3581920", "tmdb": 100088, "tvdb": 392256},
            },
            "seasons": [
                {"number": 1, "episodes": [{"number": i} for i in range(1, 10)]},
                {"number": 2, "episodes": [{"number": i} for i in range(1, 8)]},
            ],
        },
    ]

    demo_movie_ratings = {540201: 9, 102156: 10, 727319: 8, 120: 10}
    demo_show_ratings = {1388: 10, 158947: 9, 180770: 8}

    movies = normalize_movies(demo_movies, demo_movie_ratings, jw_country)
    shows = normalize_shows(demo_shows, demo_show_ratings, jw_country)
    return assemble_payload(
        username="demo_user",
        display_name="Demo Watchlist (Sample Data)",
        site_title="Movies & TV Shows Watchlist (Demo Preview)",
        jw_country=jw_country,
        movies=movies,
        shows=shows,
        default_view=default_view,
        is_demo=True,
    )


def assemble_payload(
    username: str,
    display_name: str,
    site_title: str,
    jw_country: str,
    movies: List[Dict[str, Any]],
    shows: List[Dict[str, Any]],
    default_view: str = "table",
    is_demo: bool = False,
) -> Dict[str, Any]:
    in_progress_shows = [s for s in shows if s["status"] == "in_progress"]
    completed_shows = [s for s in shows if s["status"] == "completed"]
    total_episodes = sum(int(s.get("watched_episodes") or 0) for s in shows)

    movie_minutes = sum(int(m.get("runtime") or 0) * max(1, int(m.get("plays") or 1)) for m in movies)
    show_minutes = sum(int(s.get("runtime") or 0) * int(s.get("watched_episodes") or 0) for s in shows)
    total_hours = round((movie_minutes + show_minutes) / 60)

    all_items = movies + shows
    all_items.sort(key=lambda x: x.get("last_watched_at") or "", reverse=True)

    genres = sorted({g for item in all_items for g in (item.get("genres") or [])})

    return {
        "meta": {
            "username": username,
            "display_name": display_name,
            "site_title": site_title,
            "trakt_profile_url": f"https://trakt.tv/users/{urllib.parse.quote(username, safe='')}",
            "default_justwatch_country": jw_country.lower() if jw_country.lower() in JUSTWATCH_REGIONS else "us",
            "default_view": normalize_default_view(default_view),
            "has_posters": any(bool(item.get("poster")) for item in all_items),
            "generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "is_demo": is_demo,
        },
        "stats": {
            "total_titles": len(all_items),
            "movies_count": len(movies),
            "shows_count": len(shows),
            "shows_in_progress": len(in_progress_shows),
            "shows_completed": len(completed_shows),
            "episodes_watched": total_episodes,
            "total_hours": total_hours,
        },
        "genres": genres,
        "items": all_items,
    }


def render_html(payload: Dict[str, Any]) -> str:
    """Render a completely self-contained, responsive, modern HTML page."""
    meta = payload["meta"]
    title_escaped = html.escape(meta["site_title"])
    # Safely embed JSON inside a <script> tag
    safe_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    regions_json = json.dumps(
        {code: {"name": name, "path": path} for code, (name, path) in JUSTWATCH_REGIONS.items()},
        ensure_ascii=False,
    )

    return f"""<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{title_escaped}</title>
  <meta name="description" content="Watched movies and TV shows synced automatically from Trakt.tv" />
  <style>
    :root {{
      --bg: #0b0f19;
      --bg-elevated: #121826;
      --bg-card: #161e2e;
      --bg-card-hover: #1c263b;
      --border: rgba(148, 163, 184, 0.14);
      --border-strong: rgba(148, 163, 184, 0.28);
      --text: #f1f5f9;
      --text-muted: #94a3b8;
      --text-soft: #64748b;
      --accent: #6366f1;
      --accent-soft: rgba(99, 102, 241, 0.16);
      --green: #10b981;
      --green-soft: rgba(16, 185, 129, 0.15);
      --amber: #f59e0b;
      --amber-soft: rgba(245, 158, 11, 0.15);
      --sky: #38bdf8;
      --sky-soft: rgba(56, 189, 248, 0.15);
      --rose: #f43f5e;
      --shadow: 0 10px 30px rgba(0, 0, 0, 0.35);
      --radius: 14px;
    }}

    [data-theme="light"] {{
      --bg: #f8fafc;
      --bg-elevated: #ffffff;
      --bg-card: #ffffff;
      --bg-card-hover: #f1f5f9;
      --border: rgba(15, 23, 42, 0.1);
      --border-strong: rgba(15, 23, 42, 0.2);
      --text: #0f172a;
      --text-muted: #475569;
      --text-soft: #64748b;
      --accent: #4f46e5;
      --accent-soft: rgba(79, 70, 229, 0.1);
      --green: #059669;
      --green-soft: rgba(5, 150, 105, 0.12);
      --amber: #d97706;
      --amber-soft: rgba(217, 119, 6, 0.12);
      --sky: #0284c7;
      --sky-soft: rgba(2, 132, 199, 0.12);
      --rose: #e11d48;
      --shadow: 0 6px 24px rgba(15, 23, 42, 0.08);
    }}

    * {{ box-sizing: border-box; }}

    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, Helvetica, Arial, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
      min-height: 100vh;
    }}

    .demo-banner {{
      background: linear-gradient(90deg, #4f46e5, #0ea5e9);
      color: #fff;
      text-align: center;
      padding: 10px 16px;
      font-size: 0.9rem;
      font-weight: 500;
    }}

    .container {{
      max-width: 1280px;
      margin: 0 auto;
      padding: 24px 20px 64px;
    }}

    header {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: flex-start;
      gap: 16px;
      margin-bottom: 24px;
    }}

    .title-block h1 {{
      margin: 0 0 6px;
      font-size: clamp(1.5rem, 3vw, 2.2rem);
      font-weight: 800;
      letter-spacing: -0.02em;
    }}

    .subtitle {{
      color: var(--text-muted);
      font-size: 0.95rem;
      display: flex;
      flex-wrap: wrap;
      gap: 12px;
      align-items: center;
    }}

    .subtitle a {{
      color: var(--sky);
      text-decoration: none;
      font-weight: 600;
    }}
    .subtitle a:hover {{ text-decoration: underline; }}

    .header-actions {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      align-items: center;
    }}

    .btn {{
      appearance: none;
      border: 1px solid var(--border-strong);
      background: var(--bg-elevated);
      color: var(--text);
      padding: 8px 13px;
      border-radius: 10px;
      font-size: 0.88rem;
      font-weight: 600;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      gap: 6px;
      transition: background 0.15s ease, border-color 0.15s ease, transform 0.1s ease;
    }}
    .btn:hover {{
      background: var(--bg-card-hover);
      border-color: var(--accent);
    }}
    .btn:active {{ transform: translateY(1px); }}

    /* Stats */
    .stats-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
      gap: 12px;
      margin-bottom: 24px;
    }}

    .stat-card {{
      background: var(--bg-card);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 14px 16px;
      box-shadow: var(--shadow);
    }}

    .stat-label {{
      font-size: 0.78rem;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: var(--text-muted);
      font-weight: 600;
    }}

    .stat-value {{
      font-size: 1.6rem;
      font-weight: 800;
      margin-top: 2px;
      letter-spacing: -0.02em;
    }}

    /* Controls */
    .controls {{
      background: var(--bg-elevated);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 16px;
      margin-bottom: 22px;
      display: flex;
      flex-direction: column;
      gap: 14px;
      box-shadow: var(--shadow);
    }}

    .tabs {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }}

    .tab-btn {{
      border: 1px solid var(--border);
      background: transparent;
      color: var(--text-muted);
      padding: 8px 14px;
      border-radius: 999px;
      font-size: 0.88rem;
      font-weight: 600;
      cursor: pointer;
      transition: all 0.15s ease;
    }}
    .tab-btn:hover {{
      color: var(--text);
      border-color: var(--border-strong);
    }}
    .tab-btn.active {{
      background: var(--accent);
      border-color: var(--accent);
      color: #fff;
    }}

    .controls-top {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
    }}

    .filter-row {{
      display: grid;
      grid-template-columns: minmax(220px, 1.8fr) repeat(3, minmax(150px, 1fr));
      gap: 10px;
      align-items: center;
    }}

    @media (max-width: 960px) {{
      .filter-row {{
        grid-template-columns: 1fr 1fr;
      }}
      .search-wrap {{ grid-column: 1 / -1; }}
    }}
    @media (max-width: 540px) {{
      .filter-row {{
        grid-template-columns: 1fr;
      }}
    }}

    input[type="search"], select {{
      width: 100%;
      padding: 9px 12px;
      border-radius: 10px;
      border: 1px solid var(--border-strong);
      background: var(--bg);
      color: var(--text);
      font-size: 0.9rem;
      outline: none;
    }}
    input[type="search"]:focus, select:focus {{
      border-color: var(--accent);
    }}

    .view-toggle {{
      display: inline-flex;
      flex-wrap: wrap;
      border: 1px solid var(--border-strong);
      border-radius: 10px;
      overflow: hidden;
    }}
    .view-toggle button {{
      border: none;
      border-right: 1px solid var(--border);
      background: var(--bg);
      color: var(--text-muted);
      padding: 7px 11px;
      font-size: 0.82rem;
      font-weight: 600;
      cursor: pointer;
      white-space: nowrap;
      transition: background 0.15s ease, color 0.15s ease;
    }}
    .view-toggle button:last-child {{ border-right: none; }}
    .view-toggle button:hover {{ color: var(--text); }}
    .view-toggle button.active {{
      background: var(--accent);
      color: #fff;
    }}

    .results-bar {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      margin-bottom: 14px;
      color: var(--text-muted);
      font-size: 0.9rem;
    }}

    .poster-hint {{
      font-size: 0.82rem;
      color: var(--amber);
    }}

    /* Cards Grid & Single-Row Cards */
    .cards-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
      gap: 16px;
    }}

    .cards-single {{
      display: flex;
      flex-direction: column;
      gap: 14px;
    }}

    .cards-single .card {{
      flex-direction: row;
      align-items: stretch;
    }}

    .cards-single .card-single-poster-wrap {{
      padding: 16px 0 16px 16px;
      display: flex;
      align-items: flex-start;
      flex-shrink: 0;
    }}

    .cards-single .poster-lg {{
      width: 104px;
      height: 156px;
      border-radius: 10px;
      object-fit: cover;
      background: var(--bg-elevated);
      border: 1px solid var(--border);
    }}

    .cards-single .card-single-main {{
      flex: 1;
      min-width: 0;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
    }}

    .cards-single .overview {{
      -webkit-line-clamp: unset;
      overflow: visible;
    }}

    .cards-single .card-links {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }}

    .cards-single .card-links .ext-link {{
      min-width: 105px;
      padding: 7px 12px;
    }}

    @media (max-width: 680px) {{
      .cards-single .card {{
        flex-direction: column;
      }}
      .cards-single .card-single-poster-wrap {{
        padding: 16px 16px 0;
      }}
      .cards-single .poster-lg {{
        width: 82px;
        height: 122px;
      }}
    }}

    .table-poster-cell {{
      width: 62px;
      padding: 8px 10px 8px 14px;
    }}

    .table-poster {{
      width: 46px;
      height: 69px;
      border-radius: 6px;
      object-fit: cover;
      display: block;
      background: var(--bg-elevated);
      border: 1px solid var(--border);
    }}

    .poster-placeholder {{
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 0.65rem;
      font-weight: 800;
      letter-spacing: 0.05em;
      text-transform: uppercase;
      color: var(--text-soft);
      background: var(--bg-elevated);
      border: 1px dashed var(--border-strong);
      border-radius: 6px;
    }}
    .poster-placeholder.sm {{ width: 46px; height: 69px; }}
    .poster-placeholder.lg {{ width: 104px; height: 156px; font-size: 0.75rem; border-radius: 10px; }}

    .card {{
      background: var(--bg-card);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      overflow: hidden;
      display: flex;
      flex-direction: column;
      box-shadow: var(--shadow);
      transition: transform 0.15s ease, border-color 0.15s ease;
    }}
    .card:hover {{
      transform: translateY(-2px);
      border-color: var(--border-strong);
    }}

    .card-top {{
      display: flex;
      gap: 14px;
      padding: 16px 16px 12px;
    }}

    .poster {{
      width: 74px;
      height: 110px;
      border-radius: 8px;
      object-fit: cover;
      flex-shrink: 0;
      background: var(--bg-elevated);
      border: 1px solid var(--border);
    }}

    .card-head {{
      flex: 1;
      min-width: 0;
    }}

    .badges {{
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      margin-bottom: 6px;
    }}

    .badge {{
      display: inline-flex;
      align-items: center;
      gap: 4px;
      font-size: 0.72rem;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      padding: 3px 8px;
      border-radius: 999px;
    }}
    .badge-movie {{ background: var(--sky-soft); color: var(--sky); }}
    .badge-show {{ background: var(--accent-soft); color: #818cf8; }}
    [data-theme="light"] .badge-show {{ color: var(--accent); }}
    .badge-completed {{ background: var(--green-soft); color: var(--green); }}
    .badge-progress {{ background: var(--amber-soft); color: var(--amber); }}

    .card-title {{
      margin: 0;
      font-size: 1.08rem;
      font-weight: 750;
      line-height: 1.3;
    }}

    .card-year {{
      color: var(--text-muted);
      font-weight: 500;
      font-size: 0.92rem;
      margin-left: 4px;
    }}

    .meta-line {{
      margin-top: 6px;
      font-size: 0.82rem;
      color: var(--text-muted);
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      align-items: center;
    }}

    .rating-pill {{
      font-weight: 700;
      color: var(--amber);
    }}

    .card-body {{
      padding: 0 16px 14px;
      flex: 1;
      display: flex;
      flex-direction: column;
      gap: 10px;
    }}

    .progress-box {{
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 8px 10px;
    }}

    .progress-text {{
      display: flex;
      justify-content: space-between;
      font-size: 0.8rem;
      color: var(--text-muted);
      margin-bottom: 6px;
      font-weight: 600;
    }}

    .progress-track {{
      height: 7px;
      border-radius: 999px;
      background: var(--border);
      overflow: hidden;
    }}

    .progress-fill {{
      height: 100%;
      border-radius: 999px;
      background: linear-gradient(90deg, var(--accent), var(--sky));
    }}
    .progress-fill.done {{
      background: linear-gradient(90deg, var(--green), #34d399);
    }}

    .overview {{
      margin: 0;
      font-size: 0.85rem;
      color: var(--text-muted);
      display: -webkit-box;
      -webkit-line-clamp: 3;
      -webkit-box-orient: vertical;
      overflow: hidden;
    }}

    .genres {{
      display: flex;
      flex-wrap: wrap;
      gap: 5px;
    }}

    .genre-chip {{
      font-size: 0.72rem;
      padding: 2px 8px;
      border-radius: 6px;
      background: var(--bg);
      border: 1px solid var(--border);
      color: var(--text-muted);
    }}

    .card-links {{
      display: grid;
      grid-template-columns: repeat(4, 1fr);
      gap: 6px;
      padding: 12px 16px 14px;
      border-top: 1px solid var(--border);
      background: rgba(0, 0, 0, 0.08);
    }}
    [data-theme="light"] .card-links {{
      background: rgba(15, 23, 42, 0.02);
    }}

    .ext-link {{
      text-decoration: none;
      text-align: center;
      font-size: 0.76rem;
      font-weight: 700;
      padding: 7px 6px;
      border-radius: 8px;
      border: 1px solid var(--border);
      transition: transform 0.12s ease, opacity 0.15s ease, border-color 0.15s ease;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }}
    .ext-link:hover {{
      transform: translateY(-1px);
      opacity: 0.92;
    }}

    .link-imdb {{ background: rgba(245, 197, 24, 0.16); color: #f5c518; border-color: rgba(245, 197, 24, 0.35); }}
    [data-theme="light"] .link-imdb {{ background: #fef3c7; color: #92400e; border-color: #fcd34d; }}

    .link-trakt {{ background: rgba(237, 28, 36, 0.16); color: #fb7185; border-color: rgba(237, 28, 36, 0.35); }}
    [data-theme="light"] .link-trakt {{ background: #ffe4e6; color: #be123c; border-color: #fda4af; }}

    .link-jw {{ background: rgba(251, 191, 36, 0.14); color: #38bdf8; border-color: rgba(56, 189, 248, 0.35); }}
    [data-theme="light"] .link-jw {{ background: #e0f2fe; color: #0369a1; border-color: #7dd3fc; }}

    .link-rt {{ background: rgba(250, 50, 10, 0.15); color: #fb923c; border-color: rgba(251, 146, 60, 0.35); }}
    [data-theme="light"] .link-rt {{ background: #ffedd5; color: #c2410c; border-color: #fdba74; }}

    /* Table View */
    .table-wrap {{
      overflow-x: auto;
      background: var(--bg-card);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      box-shadow: var(--shadow);
    }}

    table {{
      width: 100%;
      border-collapse: collapse;
      font-size: 0.9rem;
    }}

    th, td {{
      padding: 12px 14px;
      text-align: left;
      border-bottom: 1px solid var(--border);
      vertical-align: middle;
    }}

    th {{
      font-size: 0.76rem;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      color: var(--text-muted);
      background: var(--bg-elevated);
      position: sticky;
      top: 0;
    }}

    tr:hover td {{
      background: var(--bg-card-hover);
    }}

    .table-links {{
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
    }}
    .table-links .ext-link {{
      padding: 4px 8px;
      font-size: 0.74rem;
    }}

    .empty-state {{
      text-align: center;
      padding: 48px 20px;
      color: var(--text-muted);
      background: var(--bg-card);
      border: 1px dashed var(--border-strong);
      border-radius: var(--radius);
    }}

    footer {{
      margin-top: 40px;
      text-align: center;
      font-size: 0.84rem;
      color: var(--text-soft);
    }}
    footer a {{ color: var(--text-muted); }}

    .toast {{
      position: fixed;
      bottom: 20px;
      right: 20px;
      background: var(--accent);
      color: #fff;
      padding: 10px 16px;
      border-radius: 10px;
      font-size: 0.88rem;
      font-weight: 600;
      box-shadow: var(--shadow);
      opacity: 0;
      pointer-events: none;
      transform: translateY(10px);
      transition: opacity 0.2s ease, transform 0.2s ease;
    }}
    .toast.show {{
      opacity: 1;
      transform: translateY(0);
    }}
  </style>
</head>
<body>
  <div id="demoBanner" class="demo-banner" style="display:none;">
    Demo Preview Mode — Configure your Trakt username &amp; Client ID to load your real watched movies and TV shows.
  </div>

  <div class="container">
    <header>
      <div class="title-block">
        <h1 id="siteTitle">{title_escaped}</h1>
        <div class="subtitle">
          <span id="profileSpan"></span>
          <span id="updatedSpan"></span>
        </div>
      </div>
      <div class="header-actions">
        <button class="btn" id="shareBtn" type="button">Copy Share Link</button>
        <button class="btn" id="themeBtn" type="button">Light Mode</button>
      </div>
    </header>

    <section class="stats-grid" id="statsGrid"></section>

    <section class="controls">
      <div class="controls-top">
        <div class="tabs" id="tabs">
          <button class="tab-btn active" data-tab="all" type="button">All</button>
          <button class="tab-btn" data-tab="movies" type="button">Movies</button>
          <button class="tab-btn" data-tab="shows" type="button">All TV Shows</button>
          <button class="tab-btn" data-tab="in_progress" type="button">In Progress</button>
          <button class="tab-btn" data-tab="completed" type="button">Completed Shows</button>
        </div>
        <div class="view-toggle" id="viewToggle" role="group" aria-label="View mode">
          <button data-view="table" type="button" title="Compact table">Table</button>
          <button data-view="table_img" type="button" title="Table with TMDB posters">Table + Img</button>
          <button data-view="card_row" type="button" title="Single card per row">1 Card / Row</button>
          <button data-view="cards" type="button" title="Multi-column card grid">Cards</button>
        </div>
      </div>

      <div class="filter-row">
        <div class="search-wrap">
          <input id="searchInput" type="search" placeholder="Search title, year, genre, or network..." autocomplete="off" />
        </div>
        <select id="genreSelect" aria-label="Filter by genre">
          <option value="all">All Genres</option>
        </select>
        <select id="sortSelect" aria-label="Sort by">
          <option value="recent">Sort: Recently Watched</option>
          <option value="title">Sort: Title (A–Z)</option>
          <option value="year_desc">Sort: Release Year (Newest)</option>
          <option value="user_rating">Sort: My Rating</option>
          <option value="trakt_rating">Sort: Trakt Score</option>
          <option value="progress">Sort: Progress %</option>
        </select>
        <select id="jwRegionSelect" aria-label="JustWatch country"></select>
      </div>
    </section>

    <div class="results-bar">
      <span id="resultsCount"></span>
      <span id="posterHint" class="poster-hint" style="display:none;">Tip: Add a free TMDB_API_KEY secret in GitHub to display poster images.</span>
    </div>

    <main id="contentArea"></main>

    <footer>
      Synced from <a id="footerTraktLink" href="https://trakt.tv" target="_blank" rel="noopener noreferrer">Trakt.tv</a>
      · Links to IMDb, Trakt.tv, JustWatch &amp; Rotten Tomatoes
    </footer>
  </div>

  <div class="toast" id="toast">Link copied to clipboard!</div>

  <script id="watchlist-data" type="application/json">{safe_json}</script>
  <script>
    const DATA = JSON.parse(document.getElementById("watchlist-data").textContent);
    const JW_REGIONS = {regions_json};
    const VALID_VIEWS = ["table", "table_img", "card_row", "cards"];
    const DEFAULT_VIEW = VALID_VIEWS.includes(DATA.meta.default_view) ? DATA.meta.default_view : "table";
    const VIEW_STORAGE_KEY = `wl_view_${{DEFAULT_VIEW}}`;
    const savedView = localStorage.getItem(VIEW_STORAGE_KEY);

    const state = {{
      tab: "all",
      search: "",
      genre: "all",
      sort: "recent",
      view: VALID_VIEWS.includes(savedView) ? savedView : DEFAULT_VIEW,
      jwRegion: localStorage.getItem("wl_jw_region") || DATA.meta.default_justwatch_country || "us",
      theme: localStorage.getItem("wl_theme") || "dark",
    }};

    function esc(str) {{
      return String(str ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
    }}

    function formatDate(iso) {{
      if (!iso) return "—";
      const d = new Date(iso);
      if (isNaN(d.getTime())) return "—";
      return d.toLocaleDateString(undefined, {{ year: "numeric", month: "short", day: "numeric" }});
    }}

    function justWatchUrl(title) {{
      const region = JW_REGIONS[state.jwRegion] ? state.jwRegion : "us";
      const path = JW_REGIONS[region].path;
      return `https://www.justwatch.com/${{region}}/${{path}}?q=${{encodeURIComponent(title)}}`;
    }}

    function applyTheme() {{
      document.documentElement.setAttribute("data-theme", state.theme);
      document.getElementById("themeBtn").textContent = state.theme === "dark" ? "Light Mode" : "Dark Mode";
      localStorage.setItem("wl_theme", state.theme);
    }}

    function initHeaderAndStats() {{
      if (DATA.meta.is_demo) {{
        document.getElementById("demoBanner").style.display = "block";
      }}

      const profileSpan = document.getElementById("profileSpan");
      profileSpan.innerHTML = `Trakt profile: <a href="${{esc(DATA.meta.trakt_profile_url)}}" target="_blank" rel="noopener noreferrer">@${{esc(DATA.meta.username)}}</a>`;
      document.getElementById("footerTraktLink").href = DATA.meta.trakt_profile_url;

      const updated = DATA.meta.generated_at ? new Date(DATA.meta.generated_at).toLocaleString() : "";
      document.getElementById("updatedSpan").textContent = updated ? `· Last synced: ${{updated}}` : "";

      const s = DATA.stats;
      const statsCards = [
        {{ label: "Total Titles", value: s.total_titles }},
        {{ label: "Movies Watched", value: s.movies_count }},
        {{ label: "TV Shows", value: s.shows_count }},
        {{ label: "In Progress", value: s.shows_in_progress }},
        {{ label: "Episodes Watched", value: s.episodes_watched }},
        {{ label: "Watch Time", value: `${{s.total_hours}} hrs` }},
      ];
      document.getElementById("statsGrid").innerHTML = statsCards
        .map(c => `<div class="stat-card"><div class="stat-label">${{esc(c.label)}}</div><div class="stat-value">${{esc(c.value)}}</div></div>`)
        .join("");

      const genreSel = document.getElementById("genreSelect");
      for (const g of DATA.genres) {{
        const opt = document.createElement("option");
        opt.value = g;
        opt.textContent = g;
        genreSel.appendChild(opt);
      }}

      const jwSel = document.getElementById("jwRegionSelect");
      for (const [code, info] of Object.entries(JW_REGIONS)) {{
        const opt = document.createElement("option");
        opt.value = code;
        opt.textContent = `JustWatch: ${{info.name}}`;
        if (code === state.jwRegion) opt.selected = true;
        jwSel.appendChild(opt);
      }}

      // Update tab labels with counts
      const tabCounts = {{
        all: s.total_titles,
        movies: s.movies_count,
        shows: s.shows_count,
        in_progress: s.shows_in_progress,
        completed: s.shows_completed,
      }};
      document.querySelectorAll(".tab-btn").forEach(btn => {{
        const key = btn.dataset.tab;
        const base = btn.textContent.replace(/\\s*\\(\\d+\\)$/, "");
        btn.textContent = `${{base}} (${{tabCounts[key] ?? 0}})`;
      }});
    }}

    function getFilteredItems() {{
      const q = state.search.trim().toLowerCase();
      let list = DATA.items.filter(item => {{
        if (state.tab === "movies" && item.type !== "movie") return false;
        if (state.tab === "shows" && item.type !== "show") return false;
        if (state.tab === "in_progress" && !(item.type === "show" && item.status === "in_progress")) return false;
        if (state.tab === "completed" && !(item.type === "show" && item.status === "completed")) return false;
        if (state.genre !== "all" && !(item.genres || []).includes(state.genre)) return false;
        if (q) {{
          const hay = [
            item.title,
            item.year,
            item.network,
            ...(item.genres || []),
          ].join(" ").toLowerCase();
          if (!hay.includes(q)) return false;
        }}
        return true;
      }});

      list = [...list];
      switch (state.sort) {{
        case "title":
          list.sort((a, b) => a.title.localeCompare(b.title));
          break;
        case "year_desc":
          list.sort((a, b) => (b.year || 0) - (a.year || 0) || a.title.localeCompare(b.title));
          break;
        case "user_rating":
          list.sort((a, b) => (b.user_rating || -1) - (a.user_rating || -1) || (b.trakt_rating || 0) - (a.trakt_rating || 0));
          break;
        case "trakt_rating":
          list.sort((a, b) => (b.trakt_rating || -1) - (a.trakt_rating || -1));
          break;
        case "progress":
          list.sort((a, b) => (b.progress_pct || 0) - (a.progress_pct || 0) || a.title.localeCompare(b.title));
          break;
        case "recent":
        default:
          list.sort((a, b) => (b.last_watched_at || "").localeCompare(a.last_watched_at || ""));
          break;
      }}
      return list;
    }}

    function renderLinksHtml(item) {{
      const jw = justWatchUrl(item.title);
      return `
        <a class="ext-link link-imdb" href="${{esc(item.links.imdb)}}" target="_blank" rel="noopener noreferrer" title="Open on IMDb">IMDb</a>
        <a class="ext-link link-trakt" href="${{esc(item.links.trakt)}}" target="_blank" rel="noopener noreferrer" title="Open on Trakt.tv">Trakt</a>
        <a class="ext-link link-jw" href="${{esc(jw)}}" target="_blank" rel="noopener noreferrer" title="Find where to stream on JustWatch">JustWatch</a>
        <a class="ext-link link-rt" href="${{esc(item.links.rotten_tomatoes)}}" target="_blank" rel="noopener noreferrer" title="Search on Rotten Tomatoes">Rotten T.</a>
      `;
    }}

    function renderCardInnerParts(item) {{
      const typeBadge = item.type === "movie"
        ? `<span class="badge badge-movie">Movie</span>`
        : `<span class="badge badge-show">TV Show</span>`;

      const statusBadge = item.type === "show"
        ? `<span class="badge ${{item.status === "completed" ? "badge-completed" : "badge-progress"}}">${{esc(item.status_label)}}</span>`
        : `<span class="badge badge-completed">Watched</span>`;

      const metaParts = [];
      if (item.user_rating) metaParts.push(`<span class="rating-pill">★ My Rating: ${{item.user_rating}}/10</span>`);
      if (item.trakt_rating) metaParts.push(`<span>Trakt: ${{item.trakt_rating}}/10</span>`);
      if (item.runtime) metaParts.push(`<span>${{item.runtime}} min</span>`);
      if (item.network) metaParts.push(`<span>${{esc(item.network)}}</span>`);
      if (item.last_watched_at) metaParts.push(`<span>Last: ${{formatDate(item.last_watched_at)}}</span>`);

      const progressHtml = item.type === "show"
        ? `<div class="progress-box">
             <div class="progress-text">
               <span>${{item.watched_episodes}} / ${{item.aired_episodes}} episodes (${{item.progress_pct}}%)</span>
               <span>${{item.last_episode ? "Up to " + esc(item.last_episode) : ""}}</span>
             </div>
             <div class="progress-track">
               <div class="progress-fill ${{item.status === "completed" ? "done" : ""}}" style="width:${{item.progress_pct}}%"></div>
             </div>
           </div>`
        : "";

      const genresHtml = (item.genres || []).length
        ? `<div class="genres">${{item.genres.slice(0, 5).map(g => `<span class="genre-chip">${{esc(g)}}</span>`).join("")}}</div>`
        : "";

      return {{ typeBadge, statusBadge, metaParts, progressHtml, genresHtml }};
    }}

    function renderCards(items) {{
      return `<div class="cards-grid">${{items.map(item => {{
        const {{ typeBadge, statusBadge, metaParts, progressHtml, genresHtml }} = renderCardInnerParts(item);
        const posterHtml = item.poster
          ? `<img class="poster" src="${{esc(item.poster)}}" alt="${{esc(item.title)}} poster" loading="lazy" />`
          : "";

        return `
          <article class="card">
            <div class="card-top">
              ${{posterHtml}}
              <div class="card-head">
                <div class="badges">${{typeBadge}}${{statusBadge}}</div>
                <h2 class="card-title">${{esc(item.title)}}<span class="card-year">${{item.year ? `(${{item.year}})` : ""}}</span></h2>
                <div class="meta-line">${{metaParts.join(" · ")}}</div>
              </div>
            </div>
            <div class="card-body">
              ${{progressHtml}}
              ${{item.overview ? `<p class="overview">${{esc(item.overview)}}</p>` : ""}}
              ${{genresHtml}}
            </div>
            <div class="card-links">${{renderLinksHtml(item)}}</div>
          </article>`;
      }}).join("")}}</div>`;
    }}

    function renderCardRows(items) {{
      return `<div class="cards-single">${{items.map(item => {{
        const {{ typeBadge, statusBadge, metaParts, progressHtml, genresHtml }} = renderCardInnerParts(item);
        const posterBlock = item.poster
          ? `<div class="card-single-poster-wrap"><img class="poster-lg" src="${{esc(item.poster)}}" alt="${{esc(item.title)}} poster" loading="lazy" /></div>`
          : (DATA.meta.has_posters
              ? `<div class="card-single-poster-wrap"><div class="poster-placeholder lg">${{item.type === "movie" ? "Movie" : "TV"}}</div></div>`
              : "");

        return `
          <article class="card">
            ${{posterBlock}}
            <div class="card-single-main">
              <div class="card-top">
                <div class="card-head">
                  <div class="badges">${{typeBadge}}${{statusBadge}}</div>
                  <h2 class="card-title">${{esc(item.title)}}<span class="card-year">${{item.year ? `(${{item.year}})` : ""}}</span></h2>
                  <div class="meta-line">${{metaParts.join(" · ")}}</div>
                </div>
              </div>
              <div class="card-body">
                ${{progressHtml}}
                ${{item.overview ? `<p class="overview">${{esc(item.overview)}}</p>` : ""}}
                ${{genresHtml}}
              </div>
              <div class="card-links">${{renderLinksHtml(item)}}</div>
            </div>
          </article>`;
      }}).join("")}}</div>`;
    }}

    function renderTable(items, withPosters) {{
      const rows = items.map(item => {{
        const statusBadge = item.type === "show"
          ? `<span class="badge ${{item.status === "completed" ? "badge-completed" : "badge-progress"}}">${{esc(item.status_label)}}</span>`
          : `<span class="badge badge-movie">Movie</span>`;

        const progressCell = item.type === "show"
          ? `${{item.watched_episodes}}/${{item.aired_episodes}} (${{item.progress_pct}}%)${{item.last_episode ? ` · ${{esc(item.last_episode)}}` : ""}}`
          : `${{item.plays > 1 ? `${{item.plays}}x watched` : "Watched"}}`;

        const ratingCell = item.user_rating
          ? `<strong style="color:var(--amber)">★ ${{item.user_rating}}/10</strong>`
          : (item.trakt_rating ? `${{item.trakt_rating}}/10` : "—");

        const posterCell = withPosters
          ? `<td class="table-poster-cell">${{
              item.poster
                ? `<img class="table-poster" src="${{esc(item.poster)}}" alt="${{esc(item.title)}} poster" loading="lazy" />`
                : `<div class="poster-placeholder sm">${{item.type === "movie" ? "Movie" : "TV"}}</div>`
            }}</td>`
          : "";

        return `
          <tr>
            ${{posterCell}}
            <td><strong>${{esc(item.title)}}</strong></td>
            <td>${{item.year || "—"}}</td>
            <td>${{statusBadge}}</td>
            <td>${{progressCell}}</td>
            <td>${{ratingCell}}</td>
            <td>${{formatDate(item.last_watched_at)}}</td>
            <td><div class="table-links">${{renderLinksHtml(item)}}</div></td>
          </tr>`;
      }}).join("");

      return `
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                ${{withPosters ? "<th>Poster</th>" : ""}}
                <th>Title</th>
                <th>Year</th>
                <th>Status</th>
                <th>Progress</th>
                <th>Rating</th>
                <th>Last Watched</th>
                <th>Links</th>
              </tr>
            </thead>
            <tbody>${{rows}}</tbody>
          </table>
        </div>`;
    }}

    function render() {{
      const items = getFilteredItems();
      document.getElementById("resultsCount").textContent = `Showing ${{items.length}} of ${{DATA.items.length}} titles`;

      document.querySelectorAll("#viewToggle button").forEach(btn => {{
        btn.classList.toggle("active", btn.dataset.view === state.view);
      }});

      const posterHint = document.getElementById("posterHint");
      posterHint.style.display = (state.view === "table_img" && !DATA.meta.has_posters) ? "inline" : "none";

      const content = document.getElementById("contentArea");
      if (!items.length) {{
        content.innerHTML = `<div class="empty-state">No movies or TV shows match your current filter.</div>`;
        return;
      }}
      if (state.view === "table") {{
        content.innerHTML = renderTable(items, false);
      }} else if (state.view === "table_img") {{
        content.innerHTML = renderTable(items, true);
      }} else if (state.view === "card_row") {{
        content.innerHTML = renderCardRows(items);
      }} else {{
        content.innerHTML = renderCards(items);
      }}
    }}

    function showToast(msg) {{
      const t = document.getElementById("toast");
      t.textContent = msg;
      t.classList.add("show");
      setTimeout(() => t.classList.remove("show"), 2200);
    }}

    // Bind events
    document.querySelectorAll(".tab-btn").forEach(btn => {{
      btn.addEventListener("click", () => {{
        document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
        btn.classList.add("active");
        state.tab = btn.dataset.tab;
        render();
      }});
    }});

    document.getElementById("searchInput").addEventListener("input", e => {{
      state.search = e.target.value;
      render();
    }});

    document.getElementById("genreSelect").addEventListener("change", e => {{
      state.genre = e.target.value;
      render();
    }});

    document.getElementById("sortSelect").addEventListener("change", e => {{
      state.sort = e.target.value;
      render();
    }});

    document.getElementById("jwRegionSelect").addEventListener("change", e => {{
      state.jwRegion = e.target.value;
      localStorage.setItem("wl_jw_region", state.jwRegion);
      render();
    }});

    document.querySelectorAll("#viewToggle button").forEach(btn => {{
      btn.addEventListener("click", () => {{
        const nextView = btn.dataset.view;
        if (!VALID_VIEWS.includes(nextView)) return;
        state.view = nextView;
        localStorage.setItem(VIEW_STORAGE_KEY, nextView);
        render();
      }});
    }});

    document.getElementById("themeBtn").addEventListener("click", () => {{
      state.theme = state.theme === "dark" ? "light" : "dark";
      applyTheme();
    }});

    document.getElementById("shareBtn").addEventListener("click", async () => {{
      try {{
        await navigator.clipboard.writeText(window.location.href);
        showToast("Shareable link copied!");
      }} catch {{
        showToast("Copy the URL from your browser address bar.");
      }}
    }});

    applyTheme();
    initHeaderAndStats();
    render();
  </script>
</body>
</html>
"""


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Export Trakt.tv watched movies & TV shows to a shareable HTML page."
    )
    parser.add_argument(
        "--output-dir",
        default="docs",
        help="Output directory for index.html and data.json (default: docs)",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Generate a preview page with sample data (no Trakt API key required).",
    )
    parser.add_argument(
        "--login",
        action="store_true",
        help="Authenticate with Trakt via Device Code Flow to fetch your full history (no 25-item cap).",
    )
    parser.add_argument(
        "--write-refresh-token",
        default="",
        help="Optional file path to write the latest rotated refresh_token (for CI/GitHub Actions).",
    )
    args = parser.parse_args()

    project_root = Path(__file__).resolve().parent
    load_dotenv(project_root / ".env")
    tokens_path = project_root / TOKENS_FILENAME

    jw_country = (os.environ.get("JUSTWATCH_COUNTRY") or "ro").strip().lower()
    default_view = normalize_default_view(os.environ.get("DEFAULT_VIEW"))
    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = project_root / output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    if args.demo:
        print("[INFO] Generating demo preview page...")
        payload = build_demo_dataset(jw_country, default_view)
    else:
        username = (os.environ.get("TRAKT_USERNAME") or "").strip()
        client_id = (os.environ.get("TRAKT_CLIENT_ID") or "").strip()
        client_secret = (os.environ.get("TRAKT_CLIENT_SECRET") or "").strip() or None
        redirect_uri = (os.environ.get("TRAKT_REDIRECT_URI") or DEFAULT_REDIRECT_URI).strip()
        env_access_token = (os.environ.get("TRAKT_ACCESS_TOKEN") or "").strip() or None
        env_refresh_token = (os.environ.get("TRAKT_REFRESH_TOKEN") or "").strip() or None
        tmdb_api_key = (os.environ.get("TMDB_API_KEY") or "").strip() or None
        custom_title = (os.environ.get("SITE_TITLE") or "").strip()

        missing = []
        if not username and not args.login:
            missing.append("TRAKT_USERNAME")
        if not client_id:
            missing.append("TRAKT_CLIENT_ID")

        if missing:
            print(
                f"[ERROR] Missing required configuration: {', '.join(missing)}\n"
                "Please set them in your local .env file (or GitHub Secrets).\n"
                "You can find your Client ID on your Trakt app page (https://developer.trakt.tv/).",
                file=sys.stderr,
            )
            return 1

        saved_tokens = load_saved_tokens(tokens_path)
        access_token = env_access_token or saved_tokens.get("access_token") or None
        refresh_token = env_refresh_token or saved_tokens.get("refresh_token") or None
        created_at = int(saved_tokens.get("created_at") or 0)
        expires_in = int(saved_tokens.get("expires_in") or 0)

        if args.login:
            try:
                token_data = run_device_login(client_id, tokens_path, client_secret)
                access_token = token_data.get("access_token")
                refresh_token = token_data.get("refresh_token")
            except Exception as exc:
                print(f"[ERROR] Trakt login failed: {exc}", file=sys.stderr)
                return 1
        elif refresh_token:
            # Refresh if we have no access token yet (e.g. CI with TRAKT_REFRESH_TOKEN)
            # or if the saved local access token is expired / expiring within 5 minutes.
            token_expired = (not access_token) or (
                created_at > 0 and expires_in > 0 and time.time() >= (created_at + expires_in - 300)
            )
            if token_expired:
                print("[INFO] Refreshing Trakt OAuth access token...")
                try:
                    token_data = refresh_oauth_token(client_id, refresh_token, client_secret, redirect_uri)
                    access_token = token_data.get("access_token")
                    refresh_token = token_data.get("refresh_token") or refresh_token
                    if not env_refresh_token:
                        save_tokens(tokens_path, token_data)
                except Exception as exc:
                    print(
                        f"[ERROR] Failed to refresh Trakt OAuth token: {exc}\n"
                        "Run 'python generate.py --login' (or login_trakt.bat) to sign in again.",
                        file=sys.stderr,
                    )
                    return 1

        if args.write_refresh_token and refresh_token:
            Path(args.write_refresh_token).write_text(refresh_token, encoding="utf-8")

        client = TraktClient(client_id=client_id, access_token=access_token)

        try:
            auth_mode = "OAuth (full history)" if access_token else "Public visitor (may be capped at 25 items)"
            print(f"[INFO] Connecting to Trakt API [{auth_mode}]...")
            profile = client.fetch_profile(username)
            if not username:
                username = profile.get("username") or (profile.get("ids") or {}).get("slug") or "trakt_user"
            display_name = profile.get("name") or username

            print("[INFO] Fetching watched movies...")
            raw_movies = client.fetch_watched_movies(username)
            print(f"[INFO] Found {len(raw_movies)} watched movies.")

            print("[INFO] Fetching watched & in-progress TV shows...")
            raw_shows = client.fetch_watched_shows(username)
            print(f"[INFO] Found {len(raw_shows)} TV shows.")

            print("[INFO] Fetching personal ratings...")
            movie_ratings = client.fetch_ratings(username, "movies")
            show_ratings = client.fetch_ratings(username, "shows")
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                print(
                    "[ERROR] Trakt returned HTTP 401 Unauthorized.\n"
                    "- Your OAuth token may have expired — run 'python generate.py --login' (or login_trakt.bat).\n"
                    "- Or double-check TRAKT_CLIENT_ID / TRAKT_CLIENT_SECRET in .env.",
                    file=sys.stderr,
                )
            elif exc.code == 403:
                print(
                    "[ERROR] Trakt returned HTTP 403 Forbidden. Check your TRAKT_CLIENT_ID.",
                    file=sys.stderr,
                )
            elif exc.code == 404:
                print(
                    f"[ERROR] Trakt user '{username}' was not found (HTTP 404). "
                    "Check your exact Trakt username/slug from https://trakt.tv/users/<username>.",
                    file=sys.stderr,
                )
            else:
                print(f"[ERROR] Trakt API error: HTTP {exc.code} {exc.reason}", file=sys.stderr)
            return 1
        except Exception as exc:
            print(f"[ERROR] Failed to contact Trakt API: {exc}", file=sys.stderr)
            return 1

        if client.visitor_depth_cap and not access_token:
            print(
                f"\n[WARNING] Trakt capped unauthenticated results to {client.visitor_depth_cap} items "
                f"(X-Visitor-Depth: {client.visitor_depth_cap}).\n"
                "          To pull your COMPLETE history (all years), run 'login_trakt.bat'\n"
                "          (or 'python generate.py --login') once — no Client Secret needed!\n"
            )

        movies = normalize_movies(raw_movies, movie_ratings, jw_country)
        shows = normalize_shows(raw_shows, show_ratings, jw_country)

        if tmdb_api_key:
            print("[INFO] TMDB_API_KEY detected — fetching poster images concurrently...")
            poster_count = populate_tmdb_posters(movies + shows, tmdb_api_key)
            print(f"[INFO] Loaded {poster_count} poster images from TMDB.")

        site_title = custom_title or f"{display_name}'s Movies & TV Shows"
        payload = assemble_payload(
            username=username,
            display_name=display_name,
            site_title=site_title,
            jw_country=jw_country,
            movies=movies,
            shows=shows,
            default_view=default_view,
            is_demo=False,
        )

    html_output = render_html(payload)
    index_path = output_dir / "index.html"
    json_path = output_dir / "data.json"

    index_path.write_text(html_output, encoding="utf-8")
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    stats = payload["stats"]
    print(
        f"[DONE] Generated {index_path} and {json_path}\n"
        f"       Movies: {stats['movies_count']} | "
        f"TV Shows: {stats['shows_count']} ({stats['shows_in_progress']} in progress, {stats['shows_completed']} completed) | "
        f"Episodes: {stats['episodes_watched']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
