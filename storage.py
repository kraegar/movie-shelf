"""Shared paths, constants, config, atomic JSON persistence, and public sanitizer."""

from __future__ import annotations

import io
import json
import os
import re
import tempfile
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
DATA_DIR = BASE_DIR / "data"
MOVIES_PATH = DATA_DIR / "movies.json"
SCAN_QUEUE_PATH = DATA_DIR / "scan_queue.json"
UPC_CACHE_PATH = DATA_DIR / "upc_cache.json"
IMAGES_DIR = BASE_DIR / "images"
SITE_DIR = BASE_DIR / "site"
SITE_MOVIES_PATH = SITE_DIR / "movies.json"
TEMPLATES_DIR = BASE_DIR / "templates"

FORMATS = ["DVD", "Blu-ray", "4K"]
PLEX_MATCH_MODES = ["auto", "yes", "no", "partial"]
AVAILABILITY_STATES = ["both", "plex_only", "disc_only"]
MEDIA_TYPES = ["movie", "tv"]

PUBLIC_MOVIE_FIELDS = (
    "id",
    "media_type",
    "tmdb_id",
    "title",
    "year",
    "genres",
    "formats",
    "poster",
    "in_plex",
    "plex_match_mode",
    "availability",
    "total_seasons",
    "seasons",
    "tv_summary",
    "date_added",
    "runtime",
    "director",
    "overview",
    "notes",
)

PRIVATE_MOVIE_FIELDS = (
    "upc",
    "notes_public",
    "plex_auto_matched",
    "plex_rating_key",
    "plex_matched_title",
    "imdb_id",
    "custom_poster",
    "hidden",
)

DEFAULT_CONFIG: dict[str, Any] = {
    "tmdb_api_key": "",
    "upc_api_provider": "upcitemdb",
    "upc_api_url": "https://api.upcitemdb.com/prod/trial/lookup",
    "upc_api_key": "",
    "plex_url": "http://192.168.1.100:32400",
    "plex_token": "",
    "plex_verify_ssl": True,
    "plex_movie_libraries": [],
    "gcs_bucket": "gs://your-bucket-name",
    "gcs_prefix": "movies/",
    "site_url": "https://example.com/movies",
    "home_url": "https://example.com/",
    "site_title": "Movie Shelf",
    "admin_host": "127.0.0.1",
    "admin_port": 8001,
}


def ensure_directories() -> None:
    """Create all required project directories if they do not exist."""
    for directory in (DATA_DIR, IMAGES_DIR, SITE_DIR, TEMPLATES_DIR):
        directory.mkdir(parents=True, exist_ok=True)


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def load_json(path: Path, default: Any = None) -> Any:
    """Load JSON from disk, returning default if file is missing."""
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def save_json(path: Path, data: Any) -> None:
    """Atomically write JSON to disk with UTF-8 encoding."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.stem}_",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def load_config() -> dict[str, Any]:
    """Load config.json merged with defaults (without writing env secrets back to disk)."""
    ensure_directories()
    cfg = dict(DEFAULT_CONFIG)
    loaded = load_json(CONFIG_PATH, {})
    if isinstance(loaded, dict):
        cfg.update(loaded)
    return cfg


def get_tmdb_api_key(cfg: dict[str, Any] | None = None) -> str:
    """Return TMDB API key/token from env or config.json."""
    c = cfg if cfg is not None else load_config()
    return (os.environ.get("TMDB_API_KEY") or c.get("tmdb_api_key") or "").strip()


def get_upc_api_key(cfg: dict[str, Any] | None = None) -> str:
    """Return UPC lookup API key from env or config.json."""
    c = cfg if cfg is not None else load_config()
    return (os.environ.get("UPC_API_KEY") or c.get("upc_api_key") or "").strip()


def get_plex_url(cfg: dict[str, Any] | None = None) -> str:
    """Return Plex base URL from env or config.json."""
    c = cfg if cfg is not None else load_config()
    return (os.environ.get("PLEX_URL") or c.get("plex_url") or "").strip().rstrip("/")


def get_plex_token(cfg: dict[str, Any] | None = None) -> str:
    """Return Plex X-Plex-Token from env or config.json."""
    c = cfg if cfg is not None else load_config()
    return (os.environ.get("PLEX_TOKEN") or c.get("plex_token") or "").strip()


def normalize_title(title: str) -> str:
    """Normalize a movie title for matching (strip accents, punctuation, leading articles)."""
    if not title:
        return ""
    decomposed = unicodedata.normalize("NFKD", str(title))
    ascii_str = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    lowered = ascii_str.lower().replace("&", " and ")
    cleaned = re.sub(r"[^a-z0-9\s]", " ", lowered)
    tokens = cleaned.split()
    if tokens and tokens[0] in ("the", "a", "an") and len(tokens) > 1:
        tokens = tokens[1:]
    return " ".join(tokens)


def normalize_upc(raw: str) -> str:
    """Normalize a UPC/EAN barcode (strip non-digits; 13-digit 0-prefixed EAN-13 -> 12-digit UPC-A)."""
    digits = re.sub(r"\D+", "", str(raw or "").strip())
    if len(digits) == 13 and digits.startswith("0"):
        return digits[1:]
    return digits


def normalize_formats(formats: list[str] | None) -> list[str]:
    """Normalize and deduplicate disc formats in canonical order."""
    if not formats:
        return []
    canon = {f.lower(): f for f in FORMATS}
    seen: list[str] = []
    for raw in formats:
        key = str(raw or "").strip().lower()
        val = canon.get(key)
        if val and val not in seen:
            seen.append(val)
    return [f for f in FORMATS if f in seen]


def format_season_ranges(season_nums: list[int], total_seasons: int = 0) -> str:
    """Format sorted season numbers as ranges (e.g. 'S1–S3' or 'Complete (5S)')."""
    nums = sorted({int(s) for s in season_nums if int(s) > 0})
    if not nums:
        return "None"
    if total_seasons > 0 and nums == list(range(1, total_seasons + 1)):
        return f"Complete ({total_seasons}S)"
    ranges: list[str] = []
    start = prev = nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
        else:
            ranges.append(f"S{start}" if start == prev else f"S{start}–S{prev}")
            start = prev = n
    ranges.append(f"S{start}" if start == prev else f"S{start}–S{prev}")
    return ", ".join(ranges)


def _season_in_plex(season_entry: dict[str, Any]) -> str:
    mode = str(season_entry.get("plex_match_mode") or "auto").lower()
    if mode in ("yes", "no", "partial"):
        return mode
    return "yes" if season_entry.get("plex_auto_matched") else "no"


def _season_availability(season_entry: dict[str, Any]) -> str:
    has_disc = len(normalize_formats(season_entry.get("formats"))) > 0
    on_plex = _season_in_plex(season_entry) in ("yes", "partial")
    if has_disc and on_plex:
        return "both"
    if on_plex:
        return "plex_only"
    if has_disc:
        return "disc_only"
    return "none"


def normalize_seasons(seasons: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Deduplicate, sort, and normalize TV season entries."""
    if not seasons:
        return []
    by_num: dict[int, dict[str, Any]] = {}
    for raw in seasons:
        if not isinstance(raw, dict):
            continue
        try:
            s_num = int(raw.get("season") or 0)
        except (ValueError, TypeError):
            continue
        if s_num < 1:
            continue
        mode = str(raw.get("plex_match_mode") or "auto").lower()
        if mode not in PLEX_MATCH_MODES:
            mode = "auto"
        entry = {
            "season": s_num,
            "formats": normalize_formats(raw.get("formats")),
            "plex_match_mode": mode,
            "plex_auto_matched": bool(raw.get("plex_auto_matched", False)),
        }
        entry["in_plex"] = _season_in_plex(entry)
        entry["availability"] = _season_availability(entry)
        by_num[s_num] = entry
    return [by_num[k] for k in sorted(by_num)]


def compute_tv_summary(item: dict[str, Any]) -> dict[str, Any] | None:
    """Compute series-level completeness and display summary for TV items."""
    if str(item.get("media_type") or "movie") != "tv":
        return None
    seasons = normalize_seasons(item.get("seasons"))
    max_s = max((s["season"] for s in seasons), default=0)
    total_seasons = max(int(item.get("total_seasons") or 0), max_s)

    disc_seasons = [s["season"] for s in seasons if s["formats"]]
    plex_seasons = [s["season"] for s in seasons if s["in_plex"] in ("yes", "partial")]
    both_seasons = [s["season"] for s in seasons if s["availability"] == "both"]
    any_seasons = sorted({*disc_seasons, *plex_seasons})

    complete_on_disc = total_seasons > 0 and disc_seasons == list(range(1, total_seasons + 1))
    complete_on_plex = total_seasons > 0 and plex_seasons == list(range(1, total_seasons + 1))
    complete_on_both = total_seasons > 0 and both_seasons == list(range(1, total_seasons + 1))

    if complete_on_both:
        badge_label = "Full Both"
    elif complete_on_disc:
        badge_label = "Full Disc"
    elif complete_on_plex:
        badge_label = "Full Plex"
    elif total_seasons > 0:
        badge_label = f"{len(any_seasons)}/{total_seasons}S"
    else:
        badge_label = f"{len(any_seasons)}S"

    return {
        "total_seasons": total_seasons,
        "disc_seasons": disc_seasons,
        "plex_seasons": plex_seasons,
        "complete_on_disc": complete_on_disc,
        "complete_on_plex": complete_on_plex,
        "complete_on_both": complete_on_both,
        "disc_label": format_season_ranges(disc_seasons, total_seasons),
        "plex_label": format_season_ranges(plex_seasons, total_seasons),
        "badge_label": badge_label,
    }


def compute_in_plex(movie: dict[str, Any]) -> str:
    """Compute effective in_plex status ('yes' | 'no' | 'partial') from mode and auto-match."""
    if str(movie.get("media_type") or "movie") == "tv":
        mode = str(movie.get("plex_match_mode") or "auto").lower()
        if mode in ("yes", "no", "partial"):
            return mode
        summary = compute_tv_summary(movie)
        if not summary or not summary["plex_seasons"]:
            return "no"
        if summary["complete_on_plex"]:
            return "yes"
        if summary["disc_seasons"] and all(s in summary["plex_seasons"] for s in summary["disc_seasons"]):
            return "yes"
        return "partial"

    mode = str(movie.get("plex_match_mode") or "auto").lower()
    if mode in ("yes", "no", "partial"):
        return mode
    return "yes" if movie.get("plex_auto_matched") else "no"


def compute_availability(movie: dict[str, Any]) -> str:
    """Compute availability state ('both' | 'plex_only' | 'disc_only' | 'none')."""
    if str(movie.get("media_type") or "movie") == "tv":
        summary = compute_tv_summary(movie)
        has_disc = bool(summary and summary["disc_seasons"])
        on_plex = bool(summary and summary["plex_seasons"])
    else:
        has_disc = len(normalize_formats(movie.get("formats"))) > 0
        on_plex = compute_in_plex(movie) in ("yes", "partial")
    if has_disc and on_plex:
        return "both"
    if on_plex:
        return "plex_only"
    if has_disc:
        return "disc_only"
    return "none"


def default_movie_record(
    movie_id: str,
    tmdb_id: int | None = None,
    title: str = "",
    year: int = 0,
    genres: list[str] | None = None,
    formats: list[str] | None = None,
    media_type: str = "movie",
    total_seasons: int = 0,
    seasons: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return a full master-DB movie or TV series record with safe defaults."""
    mtype = "tv" if str(media_type).lower() == "tv" else "movie"
    norm_seasons = normalize_seasons(seasons) if mtype == "tv" else []
    if mtype == "tv":
        union_formats = normalize_formats([f for s in norm_seasons for f in s.get("formats", [])])
    else:
        union_formats = normalize_formats(formats)

    rec: dict[str, Any] = {
        "id": str(movie_id),
        "media_type": mtype,
        "tmdb_id": int(tmdb_id) if tmdb_id is not None else None,
        "imdb_id": "",
        "title": str(title),
        "year": int(year or 0),
        "genres": list(genres or []),
        "formats": union_formats,
        "poster": f"images/{movie_id}.webp",
        "in_plex": "no",
        "plex_match_mode": "auto",
        "plex_auto_matched": False,
        "plex_rating_key": "",
        "plex_matched_title": "",
        "total_seasons": int(total_seasons or 0) if mtype == "tv" else 0,
        "seasons": norm_seasons,
        "date_added": utc_now_iso(),
        "runtime": 0,
        "director": "",
        "overview": "",
        "upc": [],
        "notes": "",
        "notes_public": False,
        "custom_poster": False,
        "hidden": False,
    }
    rec["in_plex"] = compute_in_plex(rec)
    rec["availability"] = compute_availability(rec)
    if mtype == "tv":
        rec["tv_summary"] = compute_tv_summary(rec)
    return rec


def default_collection_record(collection_id: str, title: str = "") -> dict[str, Any]:
    """Return a collection record grouping multiple movies/series."""
    return {
        "id": str(collection_id),
        "title": str(title),
        "notes": "",
        "notes_public": False,
        "cover_movie_id": None,
        "movie_ids": [],
        "hidden": False,
        "date_added": utc_now_iso(),
    }


def load_movies_db() -> dict[str, Any]:
    """Load data/movies.json or return an empty structure."""
    ensure_directories()
    data = load_json(MOVIES_PATH)
    if not isinstance(data, dict):
        return {
            "meta": {
                "last_plex_sync": None,
                "last_publish": None,
                "last_modified": None,
            },
            "movies": [],
            "collections": [],
        }
    data.setdefault("meta", {})
    data.setdefault("movies", [])
    data.setdefault("collections", [])
    return data


def save_movies_db(db: dict[str, Any], touch_modified: bool = True) -> None:
    """Save data/movies.json atomically."""
    ensure_directories()
    if touch_modified:
        db.setdefault("meta", {})["last_modified"] = utc_now_iso()
    save_json(MOVIES_PATH, db)


def load_scan_queue() -> list[dict[str, Any]]:
    """Load data/scan_queue.json or return an empty list."""
    ensure_directories()
    data = load_json(SCAN_QUEUE_PATH, [])
    return data if isinstance(data, list) else []


def save_scan_queue(queue: list[dict[str, Any]]) -> None:
    """Save data/scan_queue.json atomically."""
    ensure_directories()
    save_json(SCAN_QUEUE_PATH, queue)


def load_upc_cache() -> dict[str, str]:
    """Load data/upc_cache.json mapping UPC -> raw title."""
    ensure_directories()
    data = load_json(UPC_CACHE_PATH, {})
    return data if isinstance(data, dict) else {}


def save_upc_cache(cache: dict[str, str]) -> None:
    """Save data/upc_cache.json atomically."""
    ensure_directories()
    save_json(UPC_CACHE_PATH, cache)


def has_unpublished_changes(db: dict[str, Any] | None = None) -> bool:
    """Return True if local data/config/images changed since the last publish."""
    if db is None:
        db = load_movies_db()
    meta = db.get("meta", {})
    last_publish = meta.get("last_publish")
    if not last_publish:
        return True
    try:
        last_publish_dt = datetime.fromisoformat(str(last_publish))
    except ValueError:
        return True

    last_modified = meta.get("last_modified")
    if last_modified:
        try:
            last_modified_dt = datetime.fromisoformat(str(last_modified))
            if last_modified_dt > last_publish_dt:
                return True
        except ValueError:
            return True

    publish_ts = last_publish_dt.timestamp() + 2.0
    if CONFIG_PATH.exists() and CONFIG_PATH.stat().st_mtime > publish_ts:
        return True
    if IMAGES_DIR.exists():
        for img_path in IMAGES_DIR.glob("*.webp"):
            if img_path.stat().st_mtime > publish_ts:
                return True
    return False


def save_poster_webp(
    image_bytes: bytes,
    movie_id: str,
    max_width: int = 400,
) -> tuple[int, int]:
    """Decode image bytes, resize to max_width preserving aspect ratio, and save as WebP."""
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    dest_path = IMAGES_DIR / f"{movie_id}.webp"
    with Image.open(io.BytesIO(image_bytes)) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGB")
        if img.width > max_width:
            ratio = max_width / float(img.width)
            new_height = max(1, int(round(img.height * ratio)))
            img = img.resize((max_width, new_height), Image.Resampling.LANCZOS)
        img.save(dest_path, format="WEBP", quality=84, method=6)
        return img.width, img.height


def serialize_public_movie(movie: dict[str, Any]) -> dict[str, Any]:
    """Strip all private/local-only fields using a strict public allowlist."""
    movie_id = str(movie["id"])
    mtype = "tv" if str(movie.get("media_type") or "movie") == "tv" else "movie"
    tmdb_raw = movie.get("tmdb_id")
    notes_public = bool(movie.get("notes_public", False))
    public_notes = str(movie.get("notes") or "") if notes_public else ""

    if mtype == "tv":
        norm_seasons = normalize_seasons(movie.get("seasons"))
        public_seasons = [
            {
                "season": s["season"],
                "formats": s["formats"],
                "in_plex": s["in_plex"],
                "availability": s["availability"],
            }
            for s in norm_seasons
        ]
        public_formats = normalize_formats([f for s in norm_seasons for f in s.get("formats", [])])
        tv_summary = compute_tv_summary({**movie, "media_type": "tv", "seasons": norm_seasons})
        total_seasons = tv_summary["total_seasons"] if tv_summary else 0
    else:
        public_seasons = []
        public_formats = normalize_formats(movie.get("formats"))
        tv_summary = None
        total_seasons = 0

    return {
        "id": movie_id,
        "media_type": mtype,
        "tmdb_id": int(tmdb_raw) if tmdb_raw is not None else None,
        "title": str(movie.get("title") or ""),
        "year": int(movie.get("year") or 0),
        "genres": [str(g) for g in (movie.get("genres") or []) if str(g).strip()],
        "formats": public_formats,
        "poster": str(movie.get("poster") or f"images/{movie_id}.webp"),
        "in_plex": compute_in_plex(movie),
        "plex_match_mode": str(movie.get("plex_match_mode") or "auto"),
        "availability": compute_availability(movie),
        "total_seasons": total_seasons,
        "seasons": public_seasons,
        "tv_summary": tv_summary,
        "date_added": str(movie.get("date_added") or ""),
        "runtime": int(movie.get("runtime") or 0),
        "director": str(movie.get("director") or ""),
        "overview": str(movie.get("overview") or ""),
        "notes": public_notes,
    }


def compute_collection_summary(members: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute collection-level disc/Plex completeness summary from serialized members."""
    total = len(members)
    disc_count = sum(1 for m in members if (m.get("formats") or []) or m.get("availability") in ("both", "disc_only"))
    plex_count = sum(1 for m in members if m.get("availability") in ("both", "plex_only") or m.get("in_plex") in ("yes", "partial"))
    both_count = sum(1 for m in members if m.get("availability") == "both")

    complete_on_disc = total > 0 and disc_count == total
    complete_on_plex = total > 0 and plex_count == total
    complete_on_both = total > 0 and both_count == total

    disc_label = f"All ({total})" if complete_on_disc else (f"{disc_count}/{total}" if disc_count > 0 else "None")
    plex_label = f"All ({total})" if complete_on_plex else (f"{plex_count}/{total}" if plex_count > 0 else "None")

    if complete_on_both:
        badge_label = f"{total} · Full Both"
    elif complete_on_disc:
        badge_label = f"{total} · Full Disc"
    elif complete_on_plex:
        badge_label = f"{total} · Full Plex"
    else:
        badge_label = f"{total} Movies"

    return {
        "total": total,
        "disc_count": disc_count,
        "plex_count": plex_count,
        "both_count": both_count,
        "complete_on_disc": complete_on_disc,
        "complete_on_plex": complete_on_plex,
        "complete_on_both": complete_on_both,
        "disc_label": disc_label,
        "plex_label": plex_label,
        "badge_label": badge_label,
    }


def serialize_public_collection(col: dict[str, Any], members: list[dict[str, Any]]) -> dict[str, Any]:
    """Serialize a movie collection and its stripped member items for site/movies.json."""
    summary = compute_collection_summary(members)
    cover_id = col.get("cover_movie_id")
    cover_member = next((m for m in members if m["id"] == cover_id), None) if cover_id else None
    if cover_member is not None:
        primary_poster = cover_member["poster"]
        cover_images = [primary_poster]
    else:
        primary_poster = members[0]["poster"]
        cover_images = [m["poster"] for m in members[:4]]

    if summary["disc_count"] > 0 and summary["plex_count"] > 0:
        availability = "both"
    elif summary["plex_count"] > 0:
        availability = "plex_only"
    elif summary["disc_count"] > 0:
        availability = "disc_only"
    else:
        availability = "none"

    if summary["complete_on_plex"]:
        in_plex = "yes"
    elif summary["plex_count"] > 0:
        in_plex = "partial"
    else:
        in_plex = "no"

    years = [int(m.get("year") or 0) for m in members if int(m.get("year") or 0) > 0]
    min_year = min(years) if years else 0
    max_year = max(years) if years else 0
    year_range = f"{min_year}–{max_year}" if (min_year and max_year and min_year != max_year) else (str(max_year) if max_year else "")

    genres = sorted({g for m in members for g in m.get("genres", [])})
    formats = normalize_formats([f for m in members for f in m.get("formats", [])])
    all_tv = all((m.get("media_type") or "movie") == "tv" for m in members)
    notes_public = bool(col.get("notes_public", False))
    public_notes = str(col.get("notes") or "") if notes_public else ""

    return {
        "id": f"col-{col['id']}",
        "is_collection": True,
        "collection_id": str(col["id"]),
        "media_type": "tv" if all_tv else "movie",
        "tmdb_id": None,
        "title": str(col.get("title") or "Untitled Collection"),
        "year": max_year,
        "year_range": year_range,
        "genres": genres,
        "formats": formats,
        "poster": primary_poster,
        "cover_images": cover_images,
        "in_plex": in_plex,
        "plex_match_mode": "auto",
        "availability": availability,
        "total_seasons": 0,
        "seasons": [],
        "tv_summary": None,
        "collection_summary": summary,
        "collection_movies": members,
        "date_added": str(col.get("date_added") or ""),
        "runtime": 0,
        "director": "",
        "overview": "",
        "notes": public_notes,
    }


def build_public_payload(movies_db: dict[str, Any] | None = None) -> dict[str, Any]:
    """Construct the stripped public site/movies.json payload."""
    if movies_db is None:
        movies_db = load_movies_db()

    visible_movies = [
        serialize_public_movie(m)
        for m in movies_db.get("movies", [])
        if not m.get("hidden", False)
    ]
    visible_by_id = {m["id"]: m for m in visible_movies}

    grouped_ids: set[str] = set()
    public_collections: list[dict[str, Any]] = []
    for col in movies_db.get("collections", []):
        if col.get("hidden", False):
            continue
        members: list[dict[str, Any]] = []
        for raw_mid in col.get("movie_ids", []):
            mid = str(raw_mid)
            if mid in visible_by_id and mid not in grouped_ids:
                members.append(visible_by_id[mid])
                grouped_ids.add(mid)
        if members:
            public_collections.append(serialize_public_collection(col, members))

    public_items = [m for m in visible_movies if m["id"] not in grouped_ids]
    public_items.extend(public_collections)
    public_items.sort(key=lambda m: (m["title"].lower(), m["year"]))

    genres = sorted({g for m in public_items for g in m.get("genres", [])})
    cfg = load_config()
    return {
        "generated_at": utc_now_iso(),
        "site_title": cfg.get("site_title", "Movie Shelf"),
        "home_url": cfg.get("home_url", "https://example.com/"),
        "genres": genres,
        "formats": list(FORMATS),
        "movies": public_items,
    }
