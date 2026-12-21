"""UPC lookup, disc-edition noise stripping, TMDB search/details, and poster caching."""

from __future__ import annotations

import difflib
import re
import time
import uuid
from typing import Any

import requests

from storage import (
    IMAGES_DIR,
    compute_availability,
    compute_in_plex,
    compute_tv_summary,
    default_movie_record,
    get_tmdb_api_key,
    get_upc_api_key,
    load_config,
    load_movies_db,
    load_scan_queue,
    load_upc_cache,
    normalize_formats,
    normalize_seasons,
    normalize_title,
    save_movies_db,
    save_poster_webp,
    save_scan_queue,
    save_upc_cache,
    utc_now_iso,
)


class UpcRateLimitError(Exception):
    """Raised when the UPC lookup provider returns HTTP 429."""

    def __init__(self, message: str, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after

TMDB_API_BASE = "https://api.themoviedb.org/3"
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p/w500"

_BOX_SET_PATTERNS = [
    re.compile(r"\b(trilogy|quadrilogy|collection|anthology|box\s*set|complete\s+series)\b", re.I),
    re.compile(r"\b(double|triple)\s+feature\b", re.I),
    re.compile(r"\b\d+[-\s]*(movie|film|disc|pack)\b", re.I),
    re.compile(r"\bseasons?\s*\d", re.I),
]

_NOISE_PATTERNS = [
    re.compile(r"\[[^\]]*\]"),
    re.compile(r"\((?!\s*(?:19|20)\d{2}\s*\))[^)]*\)"),
    re.compile(r"\b4k\s*(?:ultra\s*hd|uhd)\b", re.I),
    re.compile(r"\b(?:ultra\s*hd|uhd)\b", re.I),
    re.compile(r"\bblu[-\s]*ray\b", re.I),
    re.compile(r"\bdvd\b", re.I),
    re.compile(r"\b(?:digital\s*(?:copy|hd|code)?|movies\s*anywhere|ultraviolet)\b", re.I),
    re.compile(r"\b(?:steelbook|mediabook|digibook|slipcover)\b", re.I),
    re.compile(r"\b(?:widescreen|full\s*screen|pan\s*&\s*scan)\b", re.I),
    re.compile(
        r"\b(?:collector'?s|special|director'?s|extended|unrated|theatrical|anniversary|"
        r"ultimate|limited|deluxe|criterion|remastered|restored)\s*(?:edition|cut|version|collection)?\b",
        re.I,
    ),
    re.compile(r"\bregion\s*[a-c0-9]+\b", re.I),
    re.compile(r"\bcombo\s*pack\b", re.I),
]


def extract_tv_season_hint(raw_title: str) -> dict[str, Any]:
    """Detect TV series / season hints from a raw UPC title."""
    text = str(raw_title or "")
    complete_series = bool(re.search(r"\bcomplete\s+(?:series|collection)\b", text, re.I))
    seasons: list[int] = []

    for m in re.finditer(r"\bseasons?\s*(\d{1,2})\s*[-–to]+\s*(\d{1,2})\b", text, re.I):
        a, b = int(m.group(1)), int(m.group(2))
        if 1 <= a <= b <= 50:
            seasons.extend(range(a, b + 1))

    if not seasons:
        for m in re.finditer(r"\b(?:season|series)\s*(\d{1,2})\b|\bs0?(\d{1,2})\b", text, re.I):
            val = int(m.group(1) or m.group(2))
            if 1 <= val <= 50 and val not in seasons:
                seasons.append(val)

    seasons = sorted(set(seasons))
    is_tv = complete_series or bool(seasons)
    return {
        "is_tv": is_tv,
        "complete_series": complete_series,
        "seasons": seasons,
    }


def strip_disc_edition_noise(raw_title: str) -> tuple[str, int | None, bool]:
    """Strip disc/edition noise from a UPC title, extract year hint, and flag box sets."""
    text = str(raw_title or "").strip()
    if not text:
        return "", None, False

    is_box_set = any(pat.search(text) for pat in _BOX_SET_PATTERNS)
    if " / " in text or "/" in re.sub(r"\b(?:blu-ray|4k|dvd|uhd|hd)/", "", text, flags=re.I):
        # Multi-title slash separation often indicates a double/triple feature
        slash_parts = [p.strip() for p in text.split("/") if p.strip()]
        if len(slash_parts) >= 2 and all(
            not re.fullmatch(r"(?:4k|uhd|blu-ray|dvd|digital(?:\s*copy)?)", p, re.I)
            for p in slash_parts
        ):
            is_box_set = True

    year_hint: int | None = None
    year_match = re.search(r"\b((?:19|20)\d{2})\b", text)
    if year_match:
        year_hint = int(year_match.group(1))

    cleaned = text
    for pat in _NOISE_PATTERNS:
        cleaned = pat.sub(" ", cleaned)

    # Also strip TV season suffixes for cleaner TMDB TV search queries
    cleaned = re.sub(r"\b(?:the\s+)?complete\s+(?:series|collection)\b", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"\bseasons?\s*\d{1,2}(?:\s*[-–to]+\s*\d{1,2})?\b", " ", cleaned, flags=re.I)

    if year_hint is not None:
        cleaned = re.sub(rf"\(\s*{year_hint}\s*\)", " ", cleaned)

    cleaned = re.sub(r"[\+\|/:]+", " ", cleaned)
    cleaned = re.sub(r"\s+-\s*$", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -–—,.")

    return cleaned, year_hint, is_box_set


def _parse_int_header(headers: Any, key: str) -> int | None:
    val = headers.get(key)
    if val is None:
        return None
    try:
        return int(float(str(val).strip()))
    except (ValueError, TypeError):
        return None


def lookup_upc(upc: str, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Query the configured UPC lookup API (with local cache) and return {found, title, raw, cached, rate_limit_remaining}."""
    cache = load_upc_cache()
    if upc in cache and cache[upc]:
        return {
            "found": True,
            "title": cache[upc],
            "raw": None,
            "cached": True,
            "rate_limit_remaining": None,
        }

    c = cfg if cfg is not None else load_config()
    provider = str(c.get("upc_api_provider") or "upcitemdb").strip().lower()
    url = str(c.get("upc_api_url") or "https://api.upcitemdb.com/prod/trial/lookup").strip()
    api_key = get_upc_api_key(c)

    if provider == "barcodespider":
        if not api_key:
            raise RuntimeError("Barcode Spider requires upc_api_key (token) in config.json or Settings.")
        spider_url = url if "barcodespider" in url else "https://api.barcodespider.com/v1/lookup"
        resp = requests.get(
            spider_url,
            params={"token": api_key, "upc": upc},
            headers={"Accept": "application/json", "User-Agent": "MovieShelf/1.0"},
            timeout=15,
        )
        if resp.status_code == 429:
            retry_after = _parse_int_header(resp.headers, "Retry-After")
            raise UpcRateLimitError("Barcode Spider rate limit (429).", retry_after=retry_after)
        if resp.status_code == 404:
            return {"found": False, "title": "", "raw": None, "cached": False, "rate_limit_remaining": None}
        resp.raise_for_status()
        data = resp.json()
        attrs = data.get("item_attributes") if isinstance(data, dict) else None
        title = str((attrs or {}).get("title") or "").strip()
        if title:
            cache[upc] = title
            save_upc_cache(cache)
        return {"found": bool(title), "title": title, "raw": data, "cached": False, "rate_limit_remaining": None}

    if not url:
        raise RuntimeError("upc_api_url is not configured in config.json")

    headers = {"Accept": "application/json", "User-Agent": "MovieShelf/1.0"}

    def _do_request() -> requests.Response:
        if provider == "upcitemdb":
            if api_key:
                headers["user_key"] = api_key
                headers["key_type"] = "3scale"
            return requests.get(url, params={"upc": upc}, headers=headers, timeout=15)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        if "{upc}" in url:
            return requests.get(url.format(upc=upc), headers=headers, timeout=15)
        return requests.get(url, params={"upc": upc}, headers=headers, timeout=15)

    resp = _do_request()
    if resp.status_code == 429:
        retry_after = _parse_int_header(resp.headers, "Retry-After")
        reset_ts = _parse_int_header(resp.headers, "X-RateLimit-Reset")
        wait_sec = retry_after
        if wait_sec is None and reset_ts is not None:
            wait_sec = max(1, reset_ts - int(time.time()))
        if wait_sec is not None and 1 <= wait_sec <= 15:
            time.sleep(wait_sec + 0.5)
            resp = _do_request()

    if resp.status_code == 429:
        retry_after = _parse_int_header(resp.headers, "Retry-After")
        raise UpcRateLimitError(
            f"UPC lookup rate limit (429 Too Many Requests) for {upc}.",
            retry_after=retry_after,
        )

    if resp.status_code == 404:
        return {"found": False, "title": "", "raw": None, "cached": False, "rate_limit_remaining": None}
    resp.raise_for_status()
    data = resp.json()

    title = ""
    if isinstance(data, dict):
        items = data.get("items")
        if isinstance(items, list) and items:
            first = items[0]
            if isinstance(first, dict):
                title = str(first.get("title") or first.get("name") or "").strip()
        if not title:
            title = str(data.get("title") or data.get("name") or "").strip()

    if title:
        cache[upc] = title
        save_upc_cache(cache)

    remaining = _parse_int_header(resp.headers, "X-RateLimit-Remaining")
    return {
        "found": bool(title),
        "title": title,
        "raw": data,
        "cached": False,
        "rate_limit_remaining": remaining,
    }


def _tmdb_get(path: str, params: dict[str, Any] | None = None, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    api_key = get_tmdb_api_key(cfg)
    if not api_key:
        raise RuntimeError("TMDB API key is not configured (set tmdb_api_key in config.json or TMDB_API_KEY env var).")

    req_params = dict(params or {})
    headers = {"Accept": "application/json"}
    if api_key.startswith("eyJ") or len(api_key) > 60:
        headers["Authorization"] = f"Bearer {api_key}"
    else:
        req_params["api_key"] = api_key

    resp = requests.get(f"{TMDB_API_BASE}{path}", params=req_params, headers=headers, timeout=15)
    resp.raise_for_status()
    return resp.json()


def tmdb_search(
    query: str,
    year: int | None = None,
    cfg: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Search TMDB movies and return compact candidate dicts."""
    q = str(query or "").strip()
    if not q:
        return []
    params: dict[str, Any] = {"query": q, "include_adult": "false"}
    if year:
        params["year"] = int(year)
    data = _tmdb_get("/search/movie", params=params, cfg=cfg)
    results = data.get("results") or []
    candidates: list[dict[str, Any]] = []
    for item in results[:10]:
        rel = str(item.get("release_date") or "")
        yr = int(rel[:4]) if len(rel) >= 4 and rel[:4].isdigit() else 0
        poster_path = item.get("poster_path") or ""
        candidates.append(
            {
                "tmdb_id": int(item["id"]),
                "title": str(item.get("title") or ""),
                "original_title": str(item.get("original_title") or ""),
                "year": yr,
                "overview": str(item.get("overview") or ""),
                "poster_path": poster_path,
                "poster_thumb": f"https://image.tmdb.org/t/p/w185{poster_path}" if poster_path else "",
                "popularity": float(item.get("popularity") or 0.0),
            }
        )
    return candidates


def tmdb_movie_details(tmdb_id: int, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Fetch full TMDB movie details including genres, runtime, director, and imdb_id."""
    data = _tmdb_get(
        f"/movie/{int(tmdb_id)}",
        params={"append_to_response": "credits,external_ids"},
        cfg=cfg,
    )
    rel = str(data.get("release_date") or "")
    yr = int(rel[:4]) if len(rel) >= 4 and rel[:4].isdigit() else 0
    genres = [str(g.get("name")) for g in (data.get("genres") or []) if g.get("name")]

    director = ""
    crew = (data.get("credits") or {}).get("crew") or []
    directors = [str(c.get("name")) for c in crew if c.get("job") == "Director" and c.get("name")]
    if directors:
        director = ", ".join(directors[:2])

    imdb_id = str((data.get("external_ids") or {}).get("imdb_id") or data.get("imdb_id") or "")
    return {
        "tmdb_id": int(data["id"]),
        "imdb_id": imdb_id,
        "title": str(data.get("title") or ""),
        "year": yr,
        "genres": genres,
        "runtime": int(data.get("runtime") or 0),
        "director": director,
        "overview": str(data.get("overview") or ""),
        "poster_path": str(data.get("poster_path") or ""),
    }


def tmdb_search_tv(
    query: str,
    year: int | None = None,
    cfg: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Search TMDB TV shows and return compact candidate dicts."""
    q = str(query or "").strip()
    if not q:
        return []
    params: dict[str, Any] = {"query": q, "include_adult": "false"}
    if year:
        params["first_air_date_year"] = int(year)
    data = _tmdb_get("/search/tv", params=params, cfg=cfg)
    results = data.get("results") or []
    candidates: list[dict[str, Any]] = []
    for item in results[:10]:
        rel = str(item.get("first_air_date") or "")
        yr = int(rel[:4]) if len(rel) >= 4 and rel[:4].isdigit() else 0
        poster_path = item.get("poster_path") or ""
        candidates.append(
            {
                "tmdb_id": int(item["id"]),
                "media_type": "tv",
                "title": str(item.get("name") or ""),
                "original_title": str(item.get("original_name") or ""),
                "year": yr,
                "overview": str(item.get("overview") or ""),
                "poster_path": poster_path,
                "poster_thumb": f"https://image.tmdb.org/t/p/w185{poster_path}" if poster_path else "",
                "popularity": float(item.get("popularity") or 0.0),
            }
        )
    return candidates


def tmdb_tv_details(tmdb_id: int, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Fetch full TMDB TV show details including total_seasons, genres, creators, and imdb_id."""
    data = _tmdb_get(
        f"/tv/{int(tmdb_id)}",
        params={"append_to_response": "external_ids"},
        cfg=cfg,
    )
    rel = str(data.get("first_air_date") or "")
    yr = int(rel[:4]) if len(rel) >= 4 and rel[:4].isdigit() else 0
    genres = [str(g.get("name")) for g in (data.get("genres") or []) if g.get("name")]
    creators = [str(c.get("name")) for c in (data.get("created_by") or []) if c.get("name")]
    imdb_id = str((data.get("external_ids") or {}).get("imdb_id") or "")
    ep_runs = data.get("episode_run_time") or []
    runtime = int(ep_runs[0]) if ep_runs else 0
    total_seasons = int(data.get("number_of_seasons") or 0)
    return {
        "tmdb_id": int(data["id"]),
        "imdb_id": imdb_id,
        "title": str(data.get("name") or ""),
        "year": yr,
        "genres": genres,
        "runtime": runtime,
        "director": ", ".join(creators[:2]),
        "overview": str(data.get("overview") or ""),
        "poster_path": str(data.get("poster_path") or ""),
        "total_seasons": total_seasons,
    }


def download_tmdb_poster(poster_path: str, movie_id: str, refresh: bool = False) -> bool:
    """Download TMDB poster and save resized WebP to images/{movie_id}.webp."""
    if not poster_path:
        return False
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    dest = IMAGES_DIR / f"{movie_id}.webp"
    if dest.exists() and not refresh:
        return False
    url = f"{TMDB_IMAGE_BASE}{poster_path}"
    resp = requests.get(url, timeout=20)
    resp.raise_for_status()
    save_poster_webp(resp.content, movie_id)
    return True


def score_tmdb_candidates(
    cleaned_query: str,
    year_hint: int | None,
    candidates: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, float]:
    """Score TMDB candidates and return (auto_match_candidate_or_None, top_score)."""
    if not candidates or not cleaned_query:
        return None, 0.0

    norm_query = normalize_title(cleaned_query)
    scored: list[tuple[float, dict[str, Any]]] = []
    for cand in candidates:
        norm_cand = normalize_title(cand.get("title", ""))
        sim = difflib.SequenceMatcher(None, norm_query, norm_cand).ratio()
        if norm_cand == norm_query:
            sim = 1.0
        bonus = 0.0
        cand_year = int(cand.get("year") or 0)
        if year_hint and cand_year:
            if cand_year == year_hint:
                bonus += 0.1
            elif abs(cand_year - year_hint) <= 1:
                bonus += 0.04
            else:
                bonus -= 0.12
        scored.append((sim + bonus, cand))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    top_score, top_cand = scored[0]
    second_score = scored[1][0] if len(scored) > 1 else 0.0

    high_confidence = (
        top_score >= 0.88
        and (len(scored) == 1 or (year_hint and int(top_cand.get("year") or 0) == year_hint) or (top_score - second_score) >= 0.12)
    )
    return (top_cand if high_confidence else None), round(top_score, 3)


def upsert_movie_from_tmdb(
    db: dict[str, Any],
    tmdb_id: int,
    formats: list[str] | None = None,
    upc: str | None = None,
    cfg: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Add or merge a movie in db using TMDB details and cache its WebP poster."""
    movies: list[dict[str, Any]] = db.setdefault("movies", [])
    existing = next((m for m in movies if m.get("tmdb_id") == int(tmdb_id)), None)
    clean_formats = normalize_formats(formats)

    if existing is not None:
        merged_formats = normalize_formats([*(existing.get("formats") or []), *clean_formats])
        existing["formats"] = merged_formats
        if upc:
            upcs = list(existing.get("upc") or [])
            if upc not in upcs:
                upcs.append(upc)
            existing["upc"] = upcs
        existing["in_plex"] = compute_in_plex(existing)
        existing["availability"] = compute_availability(existing)
        return existing, False

    details = tmdb_movie_details(tmdb_id, cfg=cfg)
    norm_det = normalize_title(details["title"])
    existing_by_title = next(
        (
            m
            for m in movies
            if m.get("tmdb_id") is None
            and normalize_title(m.get("title", "")) == norm_det
            and (not details["year"] or not m.get("year") or abs(int(m.get("year") or 0) - details["year"]) <= 1)
        ),
        None,
    )
    if existing_by_title is not None:
        existing_by_title["tmdb_id"] = details["tmdb_id"]
        if not existing_by_title.get("imdb_id"):
            existing_by_title["imdb_id"] = details["imdb_id"]
        if not existing_by_title.get("genres"):
            existing_by_title["genres"] = details["genres"]
        if not existing_by_title.get("runtime"):
            existing_by_title["runtime"] = details["runtime"]
        if not existing_by_title.get("director"):
            existing_by_title["director"] = details["director"]
        if not existing_by_title.get("overview"):
            existing_by_title["overview"] = details["overview"]
        existing_by_title["formats"] = normalize_formats([*(existing_by_title.get("formats") or []), *clean_formats])
        if upc:
            upcs = list(existing_by_title.get("upc") or [])
            if upc not in upcs:
                upcs.append(upc)
            existing_by_title["upc"] = upcs
        existing_by_title["in_plex"] = compute_in_plex(existing_by_title)
        existing_by_title["availability"] = compute_availability(existing_by_title)
        return existing_by_title, False
    movie_id = f"tmdb-{details['tmdb_id']}"
    if any(m.get("id") == movie_id for m in movies):
        movie_id = f"tmdb-{details['tmdb_id']}-{uuid.uuid4().hex[:6]}"

    record = default_movie_record(
        movie_id=movie_id,
        tmdb_id=details["tmdb_id"],
        title=details["title"],
        year=details["year"],
        genres=details["genres"],
        formats=clean_formats,
    )
    record["imdb_id"] = details["imdb_id"]
    record["runtime"] = details["runtime"]
    record["director"] = details["director"]
    record["overview"] = details["overview"]
    if upc:
        record["upc"] = [upc]

    if details.get("poster_path"):
        try:
            download_tmdb_poster(details["poster_path"], movie_id)
        except Exception:
            pass

    movies.append(record)
    return record, True


def upsert_tv_from_tmdb(
    db: dict[str, Any],
    tmdb_id: int,
    seasons: list[int] | None = None,
    complete_series: bool = False,
    formats: list[str] | None = None,
    upc: str | None = None,
    cfg: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Add or merge a TV series by season in db using TMDB TV details."""
    items: list[dict[str, Any]] = db.setdefault("movies", [])
    details = tmdb_tv_details(tmdb_id, cfg=cfg)
    clean_formats = normalize_formats(formats)

    target_seasons = sorted({int(s) for s in (seasons or []) if int(s) > 0})
    if complete_series and details["total_seasons"] > 0:
        target_seasons = list(range(1, details["total_seasons"] + 1))
    if not target_seasons:
        target_seasons = [1]

    existing = next(
        (m for m in items if str(m.get("media_type") or "movie") == "tv" and m.get("tmdb_id") == int(tmdb_id)),
        None,
    )
    if existing is None:
        norm_det = normalize_title(details["title"])
        existing = next(
            (
                m
                for m in items
                if str(m.get("media_type") or "movie") == "tv"
                and m.get("tmdb_id") is None
                and normalize_title(m.get("title", "")) == norm_det
                and (not details["year"] or not m.get("year") or abs(int(m.get("year") or 0) - details["year"]) <= 1)
            ),
            None,
        )

    if existing is not None:
        existing["tmdb_id"] = details["tmdb_id"]
        if not existing.get("imdb_id"):
            existing["imdb_id"] = details["imdb_id"]
        if not existing.get("genres"):
            existing["genres"] = details["genres"]
        if not existing.get("overview"):
            existing["overview"] = details["overview"]
        existing["total_seasons"] = max(int(existing.get("total_seasons") or 0), details["total_seasons"], max(target_seasons))

        season_map = {s["season"]: s for s in normalize_seasons(existing.get("seasons"))}
        for s_num in target_seasons:
            cur = season_map.get(s_num, {"season": s_num, "formats": [], "plex_match_mode": "auto", "plex_auto_matched": False})
            cur["formats"] = normalize_formats([*(cur.get("formats") or []), *clean_formats])
            season_map[s_num] = cur
        existing["seasons"] = normalize_seasons(list(season_map.values()))
        existing["formats"] = normalize_formats([f for s in existing["seasons"] for f in s.get("formats", [])])
        if upc:
            upcs = list(existing.get("upc") or [])
            if upc not in upcs:
                upcs.append(upc)
            existing["upc"] = upcs
        existing["in_plex"] = compute_in_plex(existing)
        existing["availability"] = compute_availability(existing)
        existing["tv_summary"] = compute_tv_summary(existing)
        return existing, False

    movie_id = f"tv-tmdb-{details['tmdb_id']}"
    if any(m.get("id") == movie_id for m in items):
        movie_id = f"tv-tmdb-{details['tmdb_id']}-{uuid.uuid4().hex[:6]}"

    season_rows = [
        {"season": s_num, "formats": clean_formats, "plex_match_mode": "auto", "plex_auto_matched": False}
        for s_num in target_seasons
    ]
    record = default_movie_record(
        movie_id=movie_id,
        tmdb_id=details["tmdb_id"],
        title=details["title"],
        year=details["year"],
        genres=details["genres"],
        media_type="tv",
        total_seasons=max(details["total_seasons"], max(target_seasons)),
        seasons=season_rows,
    )
    record["imdb_id"] = details["imdb_id"]
    record["runtime"] = details["runtime"]
    record["director"] = details["director"]
    record["overview"] = details["overview"]
    if upc:
        record["upc"] = [upc]

    if details.get("poster_path"):
        try:
            download_tmdb_poster(details["poster_path"], movie_id)
        except Exception:
            pass

    items.append(record)
    return record, True


def process_scan_queue(max_items: int | None = None) -> dict[str, Any]:
    """Resolve pending items in data/scan_queue.json via UPC API -> TMDB."""
    cfg = load_config()
    queue = load_scan_queue()
    db = load_movies_db()

    processed = 0
    auto_resolved = 0
    needs_review = 0
    cache_hits = 0
    rate_limited = False
    retry_after: int | None = None
    db_changed = False

    for item in queue:
        if item.get("status") != "pending":
            continue
        if max_items is not None and processed >= max_items:
            break
        processed += 1
        upc = str(item.get("upc") or "").strip()
        fmt = str(item.get("format") or "Blu-ray").strip()

        # Check if this exact UPC is already linked to a movie
        existing_by_upc = next(
            (m for m in db.get("movies", []) if upc and upc in (m.get("upc") or [])),
            None,
        )
        if existing_by_upc is not None:
            existing_by_upc["formats"] = normalize_formats([*(existing_by_upc.get("formats") or []), fmt])
            existing_by_upc["in_plex"] = compute_in_plex(existing_by_upc)
            existing_by_upc["availability"] = compute_availability(existing_by_upc)
            item["status"] = "resolved"
            item["resolved_movie_id"] = existing_by_upc["id"]
            item["resolved_title"] = existing_by_upc["title"]
            item["processed_at"] = utc_now_iso()
            auto_resolved += 1
            db_changed = True
            continue

        try:
            upc_res = lookup_upc(upc, cfg=cfg)
        except UpcRateLimitError as exc:
            # Keep this item and remaining items as pending rather than flooding Needs Review
            rate_limited = True
            retry_after = exc.retry_after
            processed -= 1
            break
        except Exception as exc:
            item["status"] = "needs_review"
            item["error"] = f"UPC lookup error: {exc}"
            item["processed_at"] = utc_now_iso()
            needs_review += 1
            continue

        if upc_res.get("cached"):
            cache_hits += 1
        elif upc_res.get("rate_limit_remaining") == 0:
            # Pause briefly when per-minute trial burst bucket hits 0
            time.sleep(10.5)

        if not upc_res.get("found"):
            item["status"] = "needs_review"
            item["raw_upc_title"] = ""
            item["cleaned_query"] = ""
            item["candidates"] = []
            item["error"] = "UPC not found in lookup database"
            item["processed_at"] = utc_now_iso()
            needs_review += 1
            continue

        raw_title = upc_res["title"]
        tv_hint = extract_tv_season_hint(raw_title)
        cleaned_query, year_hint, is_box_set = strip_disc_edition_noise(raw_title)
        item["raw_upc_title"] = raw_title
        item["cleaned_query"] = cleaned_query
        item["year_hint"] = year_hint
        item["is_box_set"] = is_box_set
        item["media_type"] = "tv" if tv_hint["is_tv"] else "movie"
        item["tv_hint"] = tv_hint

        try:
            if tv_hint["is_tv"]:
                candidates = tmdb_search_tv(cleaned_query, year=year_hint, cfg=cfg)
                if not candidates and year_hint is not None:
                    candidates = tmdb_search_tv(cleaned_query, year=None, cfg=cfg)
            else:
                candidates = tmdb_search(cleaned_query, year=year_hint, cfg=cfg)
                if not candidates and year_hint is not None:
                    candidates = tmdb_search(cleaned_query, year=None, cfg=cfg)
        except Exception as exc:
            item["status"] = "needs_review"
            item["candidates"] = []
            item["error"] = f"TMDB search error: {exc}"
            item["processed_at"] = utc_now_iso()
            needs_review += 1
            continue

        item["candidates"] = candidates[:5]
        match_cand, top_score = score_tmdb_candidates(cleaned_query, year_hint, candidates)
        item["confidence"] = top_score

        if not tv_hint["is_tv"] and not is_box_set and match_cand is not None:
            try:
                movie, _ = upsert_movie_from_tmdb(
                    db,
                    tmdb_id=match_cand["tmdb_id"],
                    formats=[fmt],
                    upc=upc,
                    cfg=cfg,
                )
                item["status"] = "resolved"
                item["resolved_movie_id"] = movie["id"]
                item["resolved_title"] = movie["title"]
                item["error"] = ""
                item["processed_at"] = utc_now_iso()
                auto_resolved += 1
                db_changed = True
                continue
            except Exception as exc:
                item["error"] = f"TMDB details error: {exc}"

        item["status"] = "needs_review"
        if is_box_set:
            item["error"] = "Box set or multi-movie pack detected — please review and add titles."
        elif not candidates:
            item["error"] = "No TMDB matches found for cleaned title."
        else:
            item["error"] = "Ambiguous match — please confirm the right title."
        item["processed_at"] = utc_now_iso()
        needs_review += 1

    if db_changed:
        save_movies_db(db)
    save_scan_queue(queue)

    return {
        "processed": processed,
        "auto_resolved": auto_resolved,
        "needs_review": needs_review,
        "cache_hits": cache_hits,
        "rate_limited": rate_limited,
        "retry_after": retry_after,
        "pending_remaining": sum(1 for q in queue if q.get("status") == "pending"),
    }
