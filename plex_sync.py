"""Local Plex Media Server sync using X-Plex-Token (never published to GCS)."""

from __future__ import annotations

import argparse
import re
from typing import Any

import requests

from storage import (
    IMAGES_DIR,
    compute_availability,
    compute_in_plex,
    compute_tv_summary,
    default_movie_record,
    get_plex_token,
    get_plex_url,
    load_config,
    load_movies_db,
    normalize_formats,
    normalize_seasons,
    normalize_title,
    save_movies_db,
    save_poster_webp,
    utc_now_iso,
)


def _extract_guids(plex_item: dict[str, Any]) -> tuple[list[int], list[str]]:
    """Extract TMDB IDs and IMDb IDs from a Plex MediaContainer Metadata item."""
    tmdb_ids: list[int] = []
    imdb_ids: list[str] = []

    raw_guids: list[str] = []
    if plex_item.get("guid"):
        raw_guids.append(str(plex_item["guid"]))
    for g in plex_item.get("Guid") or []:
        if isinstance(g, dict) and g.get("id"):
            raw_guids.append(str(g["id"]))

    for g in raw_guids:
        tmdb_match = re.search(r"tmdb://(\d+)", g)
        if tmdb_match:
            val = int(tmdb_match.group(1))
            if val not in tmdb_ids:
                tmdb_ids.append(val)
        imdb_match = re.search(r"imdb://(tt\d+)", g)
        if imdb_match:
            val = imdb_match.group(1)
            if val not in imdb_ids:
                imdb_ids.append(val)
        legacy_imdb = re.search(r"(tt\d{6,})", g)
        if legacy_imdb:
            val = legacy_imdb.group(1)
            if val not in imdb_ids:
                imdb_ids.append(val)
        legacy_tmdb = re.search(r"themoviedb://(\d+)", g)
        if legacy_tmdb:
            val = int(legacy_tmdb.group(1))
            if val not in tmdb_ids:
                tmdb_ids.append(val)

    return tmdb_ids, imdb_ids


def fetch_plex_movie_index(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Query local Plex server movie libraries and build GUID + (title, year) lookup indexes."""
    c = cfg if cfg is not None else load_config()
    plex_url = get_plex_url(c)
    plex_token = get_plex_token(c)
    verify_ssl = bool(c.get("plex_verify_ssl", True))
    allowed_libs = {str(x).strip().lower() for x in (c.get("plex_movie_libraries") or []) if str(x).strip()}

    if not plex_url or not plex_token:
        raise RuntimeError(
            "Plex URL or X-Plex-Token is not configured (set plex_url/plex_token in config.json or PLEX_URL/PLEX_TOKEN env vars)."
        )

    headers = {
        "X-Plex-Token": plex_token,
        "Accept": "application/json",
    }
    sec_resp = requests.get(f"{plex_url}/library/sections", headers=headers, timeout=15, verify=verify_ssl)
    sec_resp.raise_for_status()
    sections = (sec_resp.json().get("MediaContainer") or {}).get("Directory") or []

    by_tmdb: dict[int, dict[str, Any]] = {}
    by_imdb: dict[str, dict[str, Any]] = {}
    by_title_year: dict[tuple[str, int], dict[str, Any]] = {}
    by_title_only: dict[str, list[dict[str, Any]]] = {}
    all_items: list[dict[str, Any]] = []
    seen_rating_keys: set[str] = set()
    seen_tmdb_ids: set[int] = set()
    seen_imdb_ids: set[str] = set()
    libraries_scanned: list[str] = []
    total_plex_movies = 0

    for sec in sections:
        if sec.get("type") != "movie":
            continue
        sec_title = str(sec.get("title") or "")
        if allowed_libs and sec_title.lower() not in allowed_libs:
            continue
        sec_key = sec.get("key")
        if not sec_key:
            continue

        libraries_scanned.append(sec_title)
        all_resp = requests.get(
            f"{plex_url}/library/sections/{sec_key}/all",
            params={"includeGuids": "1"},
            headers=headers,
            timeout=30,
            verify=verify_ssl,
        )
        all_resp.raise_for_status()
        items = (all_resp.json().get("MediaContainer") or {}).get("Metadata") or []

        for item in items:
            total_plex_movies += 1
            title = str(item.get("title") or "")
            year = int(item.get("year") or 0)
            rating_key = str(item.get("ratingKey") or "")
            tmdb_ids, imdb_ids = _extract_guids(item)

            genres = [str(g.get("tag")) for g in (item.get("Genre") or []) if isinstance(g, dict) and g.get("tag")]
            directors = [str(d.get("tag")) for d in (item.get("Director") or []) if isinstance(d, dict) and d.get("tag")]
            duration_ms = int(item.get("duration") or 0)
            runtime = round(duration_ms / 60000) if duration_ms > 0 else 0

            entry = {
                "rating_key": rating_key,
                "title": title,
                "year": year,
                "tmdb_id": tmdb_ids[0] if tmdb_ids else None,
                "imdb_id": imdb_ids[0] if imdb_ids else "",
                "genres": genres,
                "director": ", ".join(directors[:2]),
                "runtime": runtime,
                "overview": str(item.get("summary") or ""),
                "thumb": str(item.get("thumb") or ""),
            }

            for tid in tmdb_ids:
                by_tmdb.setdefault(tid, entry)
            for iid in imdb_ids:
                by_imdb.setdefault(iid, entry)

            norm = normalize_title(title)
            if norm:
                by_title_year.setdefault((norm, year), entry)
                by_title_only.setdefault(norm, []).append(entry)

            dedup_tmdb = entry["tmdb_id"]
            dedup_imdb = entry["imdb_id"]
            if rating_key and rating_key in seen_rating_keys:
                continue
            if dedup_tmdb is not None and dedup_tmdb in seen_tmdb_ids:
                continue
            if dedup_imdb and dedup_imdb in seen_imdb_ids:
                continue
            if rating_key:
                seen_rating_keys.add(rating_key)
            if dedup_tmdb is not None:
                seen_tmdb_ids.add(dedup_tmdb)
            if dedup_imdb:
                seen_imdb_ids.add(dedup_imdb)
            all_items.append(entry)

    return {
        "libraries_scanned": libraries_scanned,
        "total_plex_movies": total_plex_movies,
        "by_tmdb": by_tmdb,
        "by_imdb": by_imdb,
        "by_title_year": by_title_year,
        "by_title_only": by_title_only,
        "all_items": all_items,
    }


def fetch_plex_tv_index(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Query local Plex server TV show libraries and per-season children."""
    c = cfg if cfg is not None else load_config()
    plex_url = get_plex_url(c)
    plex_token = get_plex_token(c)
    verify_ssl = bool(c.get("plex_verify_ssl", True))
    allowed_libs = {str(x).strip().lower() for x in (c.get("plex_tv_libraries") or []) if str(x).strip()}

    if not plex_url or not plex_token:
        raise RuntimeError(
            "Plex URL or X-Plex-Token is not configured (set plex_url/plex_token in config.json or PLEX_URL/PLEX_TOKEN env vars)."
        )

    headers = {"X-Plex-Token": plex_token, "Accept": "application/json"}
    sec_resp = requests.get(f"{plex_url}/library/sections", headers=headers, timeout=15, verify=verify_ssl)
    sec_resp.raise_for_status()
    sections = (sec_resp.json().get("MediaContainer") or {}).get("Directory") or []

    by_tmdb: dict[int, dict[str, Any]] = {}
    by_imdb: dict[str, dict[str, Any]] = {}
    by_title_year: dict[tuple[str, int], dict[str, Any]] = {}
    by_title_only: dict[str, list[dict[str, Any]]] = {}
    all_items: list[dict[str, Any]] = []
    seen_rating_keys: set[str] = set()
    seen_tmdb_ids: set[int] = set()
    seen_imdb_ids: set[str] = set()
    libraries_scanned: list[str] = []
    total_plex_shows = 0

    for sec in sections:
        if sec.get("type") != "show":
            continue
        sec_title = str(sec.get("title") or "")
        if allowed_libs and sec_title.lower() not in allowed_libs:
            continue
        sec_key = sec.get("key")
        if not sec_key:
            continue

        libraries_scanned.append(sec_title)
        all_resp = requests.get(
            f"{plex_url}/library/sections/{sec_key}/all",
            params={"includeGuids": "1"},
            headers=headers,
            timeout=30,
            verify=verify_ssl,
        )
        all_resp.raise_for_status()
        items = (all_resp.json().get("MediaContainer") or {}).get("Metadata") or []

        for item in items:
            total_plex_shows += 1
            title = str(item.get("title") or "")
            year = int(item.get("year") or 0)
            rating_key = str(item.get("ratingKey") or "")
            tmdb_ids, imdb_ids = _extract_guids(item)
            genres = [str(g.get("tag")) for g in (item.get("Genre") or []) if isinstance(g, dict) and g.get("tag")]

            season_nums: list[int] = []
            if rating_key:
                try:
                    kids_resp = requests.get(
                        f"{plex_url}/library/metadata/{rating_key}/children",
                        headers=headers,
                        timeout=15,
                        verify=verify_ssl,
                    )
                    kids_resp.raise_for_status()
                    kids = (kids_resp.json().get("MediaContainer") or {}).get("Metadata") or []
                    season_nums = sorted(
                        {
                            int(k.get("index") or 0)
                            for k in kids
                            if k.get("type") == "season" and int(k.get("index") or 0) > 0
                        }
                    )
                except Exception:
                    season_nums = []

            entry = {
                "rating_key": rating_key,
                "title": title,
                "year": year,
                "tmdb_id": tmdb_ids[0] if tmdb_ids else None,
                "imdb_id": imdb_ids[0] if imdb_ids else "",
                "genres": genres,
                "director": "",
                "runtime": 0,
                "overview": str(item.get("summary") or ""),
                "thumb": str(item.get("thumb") or ""),
                "seasons": season_nums,
            }

            for tid in tmdb_ids:
                by_tmdb.setdefault(tid, entry)
            for iid in imdb_ids:
                by_imdb.setdefault(iid, entry)

            norm = normalize_title(title)
            if norm:
                by_title_year.setdefault((norm, year), entry)
                by_title_only.setdefault(norm, []).append(entry)

            dedup_tmdb = entry["tmdb_id"]
            dedup_imdb = entry["imdb_id"]
            if rating_key and rating_key in seen_rating_keys:
                continue
            if dedup_tmdb is not None and dedup_tmdb in seen_tmdb_ids:
                continue
            if dedup_imdb and dedup_imdb in seen_imdb_ids:
                continue
            if rating_key:
                seen_rating_keys.add(rating_key)
            if dedup_tmdb is not None:
                seen_tmdb_ids.add(dedup_tmdb)
            if dedup_imdb:
                seen_imdb_ids.add(dedup_imdb)
            all_items.append(entry)

    return {
        "libraries_scanned": libraries_scanned,
        "total_plex_shows": total_plex_shows,
        "by_tmdb": by_tmdb,
        "by_imdb": by_imdb,
        "by_title_year": by_title_year,
        "by_title_only": by_title_only,
        "all_items": all_items,
    }


def match_movie_against_index(movie: dict[str, Any], index: dict[str, Any]) -> dict[str, Any] | None:
    """Match a movie record against the Plex index (TMDB GUID -> IMDb GUID -> (normalized_title, year))."""
    tmdb_id = movie.get("tmdb_id")
    if tmdb_id is not None and int(tmdb_id) in index["by_tmdb"]:
        return index["by_tmdb"][int(tmdb_id)]

    imdb_id = str(movie.get("imdb_id") or "").strip()
    if imdb_id and imdb_id in index["by_imdb"]:
        return index["by_imdb"][imdb_id]

    norm = normalize_title(movie.get("title", ""))
    year = int(movie.get("year") or 0)
    if norm:
        if (norm, year) in index["by_title_year"]:
            return index["by_title_year"][(norm, year)]
        if year:
            for delta in (-1, 1):
                if (norm, year + delta) in index["by_title_year"]:
                    return index["by_title_year"][(norm, year + delta)]
        else:
            candidates = index["by_title_only"].get(norm) or []
            if len(candidates) == 1:
                return candidates[0]
    return None


def _download_plex_poster(
    plex_url: str,
    plex_token: str,
    thumb_path: str,
    movie_id: str,
    verify_ssl: bool = True,
) -> bool:
    if not thumb_path:
        return False
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    dest = IMAGES_DIR / f"{movie_id}.webp"
    if dest.exists():
        return False
    resp = requests.get(
        f"{plex_url}{thumb_path}",
        headers={"X-Plex-Token": plex_token},
        timeout=20,
        verify=verify_ssl,
    )
    resp.raise_for_status()
    save_poster_webp(resp.content, movie_id)
    return True


def sync_plex(cfg: dict[str, Any] | None = None, fetch_posters: bool = True) -> dict[str, Any]:
    """Sync local Plex server (movies + TV shows by season) into data/movies.json."""
    c = cfg if cfg is not None else load_config()
    plex_url = get_plex_url(c)
    plex_token = get_plex_token(c)
    verify_ssl = bool(c.get("plex_verify_ssl", True))

    index = fetch_plex_movie_index(cfg=c)
    tv_index = fetch_plex_tv_index(cfg=c)
    db = load_movies_db()
    movies: list[dict[str, Any]] = db.get("movies", [])

    matched_rating_keys: set[str] = set()
    matched_tmdb_ids: set[int] = set()
    matched_imdb_ids: set[str] = set()
    matched_tv_rating_keys: set[str] = set()
    matched_tv_tmdb_ids: set[int] = set()
    matched_tv_imdb_ids: set[str] = set()
    existing_ids: set[str] = {str(m.get("id")) for m in movies}
    posters_cached = 0

    for movie in movies:
        mtype = str(movie.get("media_type") or "movie")
        if mtype == "tv":
            hit = match_movie_against_index(movie, tv_index)
            if hit is not None:
                movie["plex_auto_matched"] = True
                movie["plex_rating_key"] = hit["rating_key"]
                movie["plex_matched_title"] = hit["title"]
                if hit.get("rating_key"):
                    matched_tv_rating_keys.add(hit["rating_key"])
                if hit.get("tmdb_id") is not None:
                    matched_tv_tmdb_ids.add(int(hit["tmdb_id"]))
                if hit.get("imdb_id"):
                    matched_tv_imdb_ids.add(str(hit["imdb_id"]))
                plex_season_set = set(hit.get("seasons") or [])
                season_map = {s["season"]: s for s in normalize_seasons(movie.get("seasons"))}
                for s_num, s_obj in season_map.items():
                    s_obj["plex_auto_matched"] = s_num in plex_season_set
                for s_num in plex_season_set:
                    if s_num not in season_map:
                        season_map[s_num] = {
                            "season": s_num,
                            "formats": [],
                            "plex_match_mode": "auto",
                            "plex_auto_matched": True,
                        }
                movie["seasons"] = normalize_seasons(list(season_map.values()))
                movie["total_seasons"] = max(int(movie.get("total_seasons") or 0), max(plex_season_set, default=0))
                if fetch_posters and hit.get("thumb") and not movie.get("custom_poster"):
                    try:
                        if _download_plex_poster(plex_url, plex_token, hit["thumb"], movie["id"], verify_ssl=verify_ssl):
                            posters_cached += 1
                    except Exception:
                        pass
            else:
                movie["plex_auto_matched"] = False
                movie["plex_rating_key"] = ""
                movie["plex_matched_title"] = ""
                season_map = {s["season"]: s for s in normalize_seasons(movie.get("seasons"))}
                for s_obj in season_map.values():
                    s_obj["plex_auto_matched"] = False
                movie["seasons"] = normalize_seasons(list(season_map.values()))
            continue

        hit = match_movie_against_index(movie, index)
        if hit is not None:
            movie["plex_auto_matched"] = True
            movie["plex_rating_key"] = hit["rating_key"]
            movie["plex_matched_title"] = hit["title"]
            if hit.get("rating_key"):
                matched_rating_keys.add(hit["rating_key"])
            if hit.get("tmdb_id") is not None:
                matched_tmdb_ids.add(int(hit["tmdb_id"]))
            if hit.get("imdb_id"):
                matched_imdb_ids.add(str(hit["imdb_id"]))
            if fetch_posters and hit.get("thumb") and not movie.get("custom_poster"):
                try:
                    if _download_plex_poster(plex_url, plex_token, hit["thumb"], movie["id"], verify_ssl=verify_ssl):
                        posters_cached += 1
                except Exception:
                    pass
        else:
            movie["plex_auto_matched"] = False
            movie["plex_rating_key"] = ""
            movie["plex_matched_title"] = ""

    # Remove stale auto-imported Plex-only records that are no longer on Plex
    kept_movies: list[dict[str, Any]] = []
    removed_stale_plex = 0
    for movie in movies:
        mtype = str(movie.get("media_type") or "movie")
        if mtype == "tv":
            seasons = normalize_seasons(movie.get("seasons"))
            has_disc = any(s["formats"] for s in seasons)
        else:
            has_disc = len(normalize_formats(movie.get("formats"))) > 0
        is_stale_plex_only = (
            not has_disc
            and str(movie.get("plex_match_mode") or "auto") == "auto"
            and not movie.get("plex_auto_matched")
            and not (movie.get("upc") or [])
            and not str(movie.get("notes") or "").strip()
        )
        if is_stale_plex_only:
            removed_stale_plex += 1
            continue
        kept_movies.append(movie)

    # Import unmatched Plex movies as plex_only
    imported_plex_only = 0
    for item in index["all_items"]:
        rk = item.get("rating_key") or ""
        tid = item.get("tmdb_id")
        iid = item.get("imdb_id") or ""
        if (
            (rk and rk in matched_rating_keys)
            or (tid is not None and int(tid) in matched_tmdb_ids)
            or (iid and iid in matched_imdb_ids)
        ):
            continue

        base_id = f"tmdb-{tid}" if tid is not None else f"plex-{rk}"
        movie_id = base_id if base_id not in existing_ids else f"plex-{rk}"
        if movie_id in existing_ids:
            continue
        existing_ids.add(movie_id)

        rec = default_movie_record(
            movie_id=movie_id,
            tmdb_id=tid,
            title=item["title"],
            year=item["year"],
            genres=item["genres"],
            formats=[],
        )
        rec["imdb_id"] = item["imdb_id"]
        rec["runtime"] = item["runtime"]
        rec["director"] = item["director"]
        rec["overview"] = item["overview"]
        rec["plex_auto_matched"] = True
        rec["plex_rating_key"] = rk
        rec["plex_matched_title"] = item["title"]
        rec["in_plex"] = "yes"
        rec["availability"] = "plex_only"

        if fetch_posters and item.get("thumb"):
            try:
                if _download_plex_poster(plex_url, plex_token, item["thumb"], movie_id, verify_ssl=verify_ssl):
                    posters_cached += 1
            except Exception:
                pass

        kept_movies.append(rec)
        imported_plex_only += 1

    # Import unmatched Plex TV shows as plex_only
    imported_tv_plex_only = 0
    for item in tv_index["all_items"]:
        rk = item.get("rating_key") or ""
        tid = item.get("tmdb_id")
        iid = item.get("imdb_id") or ""
        if (
            (rk and rk in matched_tv_rating_keys)
            or (tid is not None and int(tid) in matched_tv_tmdb_ids)
            or (iid and iid in matched_tv_imdb_ids)
        ):
            continue

        base_id = f"tv-tmdb-{tid}" if tid is not None else f"plex-tv-{rk}"
        show_id = base_id if base_id not in existing_ids else f"plex-tv-{rk}"
        if show_id in existing_ids:
            continue
        existing_ids.add(show_id)

        s_rows = [
            {"season": s_num, "formats": [], "plex_match_mode": "auto", "plex_auto_matched": True}
            for s_num in (item.get("seasons") or [1])
        ]
        rec = default_movie_record(
            movie_id=show_id,
            tmdb_id=tid,
            title=item["title"],
            year=item["year"],
            genres=item["genres"],
            media_type="tv",
            total_seasons=max(item.get("seasons") or [0]),
            seasons=s_rows,
        )
        rec["imdb_id"] = item["imdb_id"]
        rec["overview"] = item["overview"]
        rec["plex_auto_matched"] = True
        rec["plex_rating_key"] = rk
        rec["plex_matched_title"] = item["title"]

        if fetch_posters and item.get("thumb"):
            try:
                if _download_plex_poster(plex_url, plex_token, item["thumb"], show_id, verify_ssl=verify_ssl):
                    posters_cached += 1
            except Exception:
                pass

        kept_movies.append(rec)
        imported_tv_plex_only += 1

    both_count = 0
    plex_only_count = 0
    disc_only_count = 0
    for movie in kept_movies:
        if str(movie.get("media_type") or "movie") == "tv":
            movie["seasons"] = normalize_seasons(movie.get("seasons"))
            movie["formats"] = normalize_formats([f for s in movie["seasons"] for f in s.get("formats", [])])
            movie["tv_summary"] = compute_tv_summary(movie)
        movie["in_plex"] = compute_in_plex(movie)
        avail = compute_availability(movie)
        movie["availability"] = avail
        if avail == "both":
            both_count += 1
        elif avail == "plex_only":
            plex_only_count += 1
        elif avail == "disc_only":
            disc_only_count += 1

    db["movies"] = kept_movies
    db.setdefault("meta", {})["last_plex_sync"] = utc_now_iso()
    save_movies_db(db)

    return {
        "libraries_scanned": index["libraries_scanned"] + tv_index["libraries_scanned"],
        "total_plex_movies": index["total_plex_movies"],
        "total_plex_shows": tv_index["total_plex_shows"],
        "owned_movies": len(kept_movies),
        "imported_plex_only": imported_plex_only,
        "imported_tv_plex_only": imported_tv_plex_only,
        "removed_stale_plex": removed_stale_plex,
        "both_count": both_count,
        "plex_only_count": plex_only_count,
        "disc_only_count": disc_only_count,
        "posters_cached": posters_cached,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync local Plex Media Server movie availability.")
    parser.parse_args()
    summary = sync_plex()
    print(
        f"Scanned {len(summary['libraries_scanned'])} Plex libraries ({summary['total_plex_movies']} items). "
        f"Imported {summary['imported_plex_only']} Plex-only. "
        f"States: {summary['both_count']} both, {summary['plex_only_count']} Plex-only, {summary['disc_only_count']} disc-only."
    )


if __name__ == "__main__":
    main()
