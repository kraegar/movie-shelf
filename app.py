"""Local FastAPI admin & barcode scanner server for Movie Shelf."""

from __future__ import annotations

import argparse
import asyncio
import base64
import os
import re
import signal
import sys
import uuid
from typing import Any

import requests
import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import ensure_ssl_cert
import plex_sync
import publish
import tmdb_upc
from storage import (
    AVAILABILITY_STATES,
    CONFIG_PATH,
    FORMATS,
    IMAGES_DIR,
    MEDIA_TYPES,
    PLEX_MATCH_MODES,
    SITE_DIR,
    SITE_MOVIES_PATH,
    TEMPLATES_DIR,
    compute_availability,
    compute_in_plex,
    compute_tv_summary,
    default_collection_record,
    default_movie_record,
    ensure_directories,
    get_plex_token,
    get_plex_url,
    get_tmdb_api_key,
    get_upc_api_key,
    has_unpublished_changes,
    load_config,
    load_movies_db,
    load_scan_queue,
    normalize_formats,
    normalize_seasons,
    normalize_upc,
    save_json,
    save_movies_db,
    save_poster_webp,
    save_scan_queue,
    utc_now_iso,
)

ensure_directories()
if not SITE_MOVIES_PATH.exists():
    publish.build_public_site()

app = FastAPI(title="Movie Shelf Admin", docs_url=None, redoc_url=None)


class ScanPayload(BaseModel):
    upc: str
    format: str = "Blu-ray"


class ResolveQueuePayload(BaseModel):
    tmdb_id: int | None = None
    media_type: str = "movie"
    seasons: list[int] | None = None
    complete_series: bool = False
    title: str | None = None
    year: int | None = None
    formats: list[str] | None = None
    keep_open: bool = False


class CreateMoviePayload(BaseModel):
    tmdb_id: int | None = None
    media_type: str = "movie"
    seasons: list[int] | None = None
    complete_series: bool = False
    total_seasons: int = 0
    title: str | None = None
    year: int = 0
    genres: list[str] = []
    formats: list[str] = ["Blu-ray"]
    plex_match_mode: str = "auto"
    notes: str = ""
    notes_public: bool = False


class UpdateMoviePayload(BaseModel):
    title: str | None = None
    year: int | None = None
    genres: list[str] | None = None
    formats: list[str] | None = None
    plex_match_mode: str | None = None
    total_seasons: int | None = None
    seasons: list[dict[str, Any]] | None = None
    notes: str | None = None
    notes_public: bool | None = None
    hidden: bool | None = None
    runtime: int | None = None
    director: str | None = None
    overview: str | None = None


class RematchMoviePayload(BaseModel):
    tmdb_id: int
    media_type: str | None = None
    force_poster: bool = False


class PosterUploadPayload(BaseModel):
    image_data_url: str | None = None
    image_url: str | None = None


class ConfigUpdatePayload(BaseModel):
    tmdb_api_key: str | None = None
    upc_api_provider: str | None = None
    upc_api_url: str | None = None
    upc_api_key: str | None = None
    plex_url: str | None = None
    plex_token: str | None = None
    plex_verify_ssl: bool | None = None
    plex_movie_libraries: list[str] | None = None
    gcs_bucket: str | None = None
    gcs_prefix: str | None = None
    site_url: str | None = None
    home_url: str | None = None
    site_title: str | None = None


class PublishPayload(BaseModel):
    dry_run: bool = False


class CollectionPayload(BaseModel):
    title: str
    notes: str = ""
    notes_public: bool = False
    cover_movie_id: str | None = None
    movie_ids: list[str] = []
    hidden: bool = False


def _public_config_summary(cfg: dict[str, Any]) -> dict[str, Any]:
    return {
        "upc_api_provider": cfg.get("upc_api_provider", "upcitemdb"),
        "upc_api_url": cfg.get("upc_api_url", ""),
        "plex_url": get_plex_url(cfg),
        "plex_verify_ssl": bool(cfg.get("plex_verify_ssl", True)),
        "plex_movie_libraries": cfg.get("plex_movie_libraries", []),
        "gcs_bucket": cfg.get("gcs_bucket", ""),
        "gcs_prefix": cfg.get("gcs_prefix", ""),
        "site_url": cfg.get("site_url", ""),
        "home_url": cfg.get("home_url", ""),
        "site_title": cfg.get("site_title", "Movie Shelf"),
        "has_tmdb_key": bool(get_tmdb_api_key(cfg)),
        "has_plex_token": bool(get_plex_token(cfg)),
        "has_upc_key": bool(get_upc_api_key(cfg)),
    }


@app.get("/", response_class=HTMLResponse)
def admin_home() -> HTMLResponse:
    admin_html = TEMPLATES_DIR / "admin.html"
    if not admin_html.exists():
        raise HTTPException(status_code=404, detail="templates/admin.html not found")
    return HTMLResponse(admin_html.read_text(encoding="utf-8"))


@app.get("/scan", response_class=HTMLResponse)
def scan_page() -> HTMLResponse:
    scan_html = TEMPLATES_DIR / "scan.html"
    if not scan_html.exists():
        raise HTTPException(status_code=404, detail="templates/scan.html not found")
    return HTMLResponse(scan_html.read_text(encoding="utf-8"))


@app.get("/api/scan-info")
def get_scan_info(request: Request) -> dict[str, Any]:
    cfg = load_config()
    lan_ip = ensure_ssl_cert.get_lan_ip()
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    scheme = forwarded_proto or request.url.scheme or "http"
    port = request.url.port or int(cfg.get("admin_port", 8001))
    tailscale_url = (os.environ.get("TAILSCALE_SCAN_URL") or "").strip()
    if tailscale_url:
        scan_url = tailscale_url
        https_enabled = tailscale_url.startswith("https://")
    else:
        default_port = (scheme == "https" and port == 443) or (scheme == "http" and port == 80)
        port_part = "" if default_port else f":{port}"
        scan_url = f"{scheme}://{lan_ip}{port_part}/scan"
        https_enabled = scheme == "https"
    return {
        "lan_ip": lan_ip,
        "scheme": scheme,
        "port": port,
        "scan_url": scan_url,
        "https_enabled": https_enabled,
        "tailscale": bool(tailscale_url),
    }


@app.post("/api/scan")
def enqueue_scan(payload: ScanPayload) -> dict[str, Any]:
    """Immediately append raw scan to data/scan_queue.json without blocking on external APIs."""
    upc = normalize_upc(payload.upc)
    if not upc:
        raise HTTPException(status_code=400, detail="UPC code is required")

    fmt_list = normalize_formats([payload.format])
    fmt = fmt_list[0] if fmt_list else "Blu-ray"

    queue = load_scan_queue()
    existing = next(
        (
            q
            for q in queue
            if q.get("status") in ("pending", "needs_review")
            and normalize_upc(q.get("upc", "")) == upc
        ),
        None,
    )
    if existing is not None:
        return {"status": "duplicate", "scan": existing, "queue_length": len(queue)}

    entry = {
        "id": uuid.uuid4().hex[:12],
        "upc": upc,
        "format": fmt,
        "scanned_at": utc_now_iso(),
        "status": "pending",
    }
    queue.append(entry)
    save_scan_queue(queue)
    return {"status": "ok", "scan": entry, "queue_length": len(queue)}


@app.get("/api/data")
def get_all_data() -> dict[str, Any]:
    db = load_movies_db()
    queue = load_scan_queue()
    cfg = load_config()
    movies = db.get("movies", [])
    for m in movies:
        m["media_type"] = "tv" if str(m.get("media_type") or "movie") == "tv" else "movie"
        if m["media_type"] == "tv":
            m["seasons"] = normalize_seasons(m.get("seasons"))
            m["formats"] = normalize_formats([f for s in m["seasons"] for f in s.get("formats", [])])
            m["tv_summary"] = compute_tv_summary(m)
        m["in_plex"] = compute_in_plex(m)
        m["availability"] = compute_availability(m)
    return {
        "meta": db.get("meta", {}),
        "has_unpublished_changes": has_unpublished_changes(db),
        "last_publish": db.get("meta", {}).get("last_publish"),
        "movies": movies,
        "collections": db.get("collections", []),
        "scan_queue": queue,
        "config": _public_config_summary(cfg),
        "formats": FORMATS,
        "plex_match_modes": PLEX_MATCH_MODES,
        "availability_states": AVAILABILITY_STATES,
        "media_types": MEDIA_TYPES,
    }


@app.post("/api/queue/process")
def process_queue() -> dict[str, Any]:
    try:
        summary = tmdb_upc.process_scan_queue()
        return {"status": "ok", "summary": summary}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/queue/{scan_id}/resolve")
def resolve_queue_item(scan_id: str, payload: ResolveQueuePayload) -> dict[str, Any]:
    queue = load_scan_queue()
    item = next((q for q in queue if q.get("id") == scan_id), None)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Scan item {scan_id} not found")

    db = load_movies_db()
    upc = str(item.get("upc") or "").strip()
    fmt = payload.formats if payload.formats is not None else [item.get("format") or "Blu-ray"]

    if payload.tmdb_id is not None:
        try:
            if str(payload.media_type or "movie") == "tv":
                movie, created = tmdb_upc.upsert_tv_from_tmdb(
                    db,
                    tmdb_id=payload.tmdb_id,
                    seasons=payload.seasons,
                    complete_series=payload.complete_series,
                    formats=fmt,
                    upc=upc or None,
                )
            else:
                movie, created = tmdb_upc.upsert_movie_from_tmdb(
                    db,
                    tmdb_id=payload.tmdb_id,
                    formats=fmt,
                    upc=upc or None,
                )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"TMDB lookup failed: {exc}") from exc
    elif payload.title and payload.title.strip():
        movie_id = f"manual-{uuid.uuid4().hex[:8]}"
        movie = default_movie_record(
            movie_id=movie_id,
            tmdb_id=None,
            title=payload.title.strip(),
            year=int(payload.year or 0),
            formats=fmt,
        )
        if upc:
            movie["upc"] = [upc]
        db.setdefault("movies", []).append(movie)
        created = True
    else:
        raise HTTPException(status_code=400, detail="Provide tmdb_id or title to resolve scan item")

    resolved_list: list[dict[str, str]] = list(item.get("resolved_movies") or [])
    if not any(rm.get("id") == movie["id"] for rm in resolved_list):
        resolved_list.append({"id": movie["id"], "title": movie["title"]})
    item["resolved_movies"] = resolved_list
    item["resolved_movie_id"] = movie["id"]
    item["resolved_title"] = ", ".join(rm["title"] for rm in resolved_list)
    item["error"] = ""
    item["processed_at"] = utc_now_iso()
    item["status"] = "needs_review" if payload.keep_open else "resolved"

    save_movies_db(db)
    save_scan_queue(queue)
    return {"status": "ok", "created": created, "movie": movie, "scan": item}


@app.post("/api/queue/{scan_id}/done")
def finish_queue_split(scan_id: str) -> dict[str, Any]:
    """Mark a multi-movie split scan item as resolved once all titles are added."""
    queue = load_scan_queue()
    item = next((q for q in queue if q.get("id") == scan_id), None)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Scan item {scan_id} not found")
    resolved_list = item.get("resolved_movies") or []
    if not resolved_list:
        raise HTTPException(status_code=400, detail="Add at least one movie before finishing.")
    item["status"] = "resolved"
    item["resolved_title"] = ", ".join(rm["title"] for rm in resolved_list)
    item["error"] = ""
    item["processed_at"] = utc_now_iso()
    save_scan_queue(queue)
    return {"status": "ok", "scan": item}


@app.delete("/api/queue/{scan_id}")
def delete_queue_item(scan_id: str) -> dict[str, Any]:
    queue = load_scan_queue()
    new_queue = [q for q in queue if q.get("id") != scan_id]
    if len(new_queue) == len(queue):
        raise HTTPException(status_code=404, detail=f"Scan item {scan_id} not found")
    save_scan_queue(new_queue)
    return {"status": "ok", "deleted": scan_id}


@app.post("/api/queue/clear-resolved")
def clear_resolved_queue() -> dict[str, Any]:
    queue = load_scan_queue()
    remaining = [q for q in queue if q.get("status") != "resolved"]
    removed = len(queue) - len(remaining)
    save_scan_queue(remaining)
    return {"status": "ok", "removed": removed}


@app.post("/api/queue/requeue-errors")
def requeue_errors() -> dict[str, Any]:
    """Reset 429/UPC-lookup-error items from needs_review back to pending."""
    queue = load_scan_queue()
    requeued = 0
    for item in queue:
        if item.get("status") == "needs_review":
            err = str(item.get("error") or "")
            if "429" in err or "UPC lookup error" in err:
                item["status"] = "pending"
                item["error"] = ""
                requeued += 1
    if requeued:
        save_scan_queue(queue)
    return {"status": "ok", "requeued": requeued}


@app.get("/api/tmdb/search")
def search_tmdb(
    q: str = Query(..., min_length=1),
    year: int | None = Query(default=None),
    media_type: str = Query(default="movie"),
) -> dict[str, Any]:
    try:
        if media_type == "tv":
            results = tmdb_upc.tmdb_search_tv(q, year=year)
        else:
            results = tmdb_upc.tmdb_search(q, year=year)
        return {"status": "ok", "results": results}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/movies")
def create_movie(payload: CreateMoviePayload) -> dict[str, Any]:
    db = load_movies_db()
    mtype = "tv" if str(payload.media_type or "movie") == "tv" else "movie"
    if payload.tmdb_id is not None:
        try:
            if mtype == "tv":
                movie, created = tmdb_upc.upsert_tv_from_tmdb(
                    db,
                    tmdb_id=payload.tmdb_id,
                    seasons=payload.seasons,
                    complete_series=payload.complete_series,
                    formats=payload.formats,
                )
            else:
                movie, created = tmdb_upc.upsert_movie_from_tmdb(
                    db,
                    tmdb_id=payload.tmdb_id,
                    formats=payload.formats,
                )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"TMDB error: {exc}") from exc
    else:
        if not payload.title or not payload.title.strip():
            raise HTTPException(status_code=400, detail="Either tmdb_id or title is required")
        movie_id = f"{'tv-' if mtype == 'tv' else ''}manual-{uuid.uuid4().hex[:8]}"
        season_rows = (
            [{"season": s, "formats": payload.formats, "plex_match_mode": "auto"} for s in (payload.seasons or [1])]
            if mtype == "tv"
            else []
        )
        movie = default_movie_record(
            movie_id=movie_id,
            tmdb_id=None,
            title=payload.title.strip(),
            year=payload.year,
            genres=payload.genres,
            formats=payload.formats,
            media_type=mtype,
            total_seasons=payload.total_seasons,
            seasons=season_rows,
        )
        db.setdefault("movies", []).append(movie)
        created = True

    if payload.plex_match_mode in PLEX_MATCH_MODES:
        movie["plex_match_mode"] = payload.plex_match_mode
    if payload.notes:
        movie["notes"] = payload.notes
    movie["notes_public"] = bool(payload.notes_public)
    movie["in_plex"] = compute_in_plex(movie)
    movie["availability"] = compute_availability(movie)
    if mtype == "tv":
        movie["tv_summary"] = compute_tv_summary(movie)

    save_movies_db(db)
    return {"status": "ok", "created": created, "movie": movie}


@app.put("/api/movies/{movie_id}")
def update_movie(movie_id: str, payload: UpdateMoviePayload) -> dict[str, Any]:
    db = load_movies_db()
    movie = next((m for m in db.get("movies", []) if m.get("id") == movie_id), None)
    if movie is None:
        raise HTTPException(status_code=404, detail=f"Movie {movie_id} not found")

    if payload.title is not None:
        movie["title"] = payload.title.strip() or movie.get("title", "")
    if payload.year is not None:
        movie["year"] = int(payload.year)
    if payload.genres is not None:
        movie["genres"] = [str(g).strip() for g in payload.genres if str(g).strip()]
    if payload.formats is not None and str(movie.get("media_type") or "movie") != "tv":
        movie["formats"] = normalize_formats(payload.formats)
    if payload.total_seasons is not None and str(movie.get("media_type") or "movie") == "tv":
        movie["total_seasons"] = max(0, int(payload.total_seasons))
    if payload.seasons is not None and str(movie.get("media_type") or "movie") == "tv":
        existing_auto = {
            int(s["season"]): bool(s.get("plex_auto_matched", False))
            for s in normalize_seasons(movie.get("seasons"))
        }
        merged_seasons = []
        for s in payload.seasons:
            s_num = int(s.get("season") or 0)
            if s_num < 1:
                continue
            merged_seasons.append(
                {
                    **s,
                    "plex_auto_matched": s.get("plex_auto_matched", existing_auto.get(s_num, False)),
                }
            )
        movie["seasons"] = normalize_seasons(merged_seasons)
        movie["formats"] = normalize_formats([f for s in movie["seasons"] for f in s.get("formats", [])])
    if payload.plex_match_mode is not None:
        if payload.plex_match_mode not in PLEX_MATCH_MODES:
            raise HTTPException(status_code=400, detail=f"Invalid plex_match_mode: {payload.plex_match_mode}")
        movie["plex_match_mode"] = payload.plex_match_mode
    if payload.notes is not None:
        movie["notes"] = payload.notes
    if payload.notes_public is not None:
        movie["notes_public"] = bool(payload.notes_public)
    if payload.hidden is not None:
        movie["hidden"] = bool(payload.hidden)
    if payload.runtime is not None:
        movie["runtime"] = int(payload.runtime)
    if payload.director is not None:
        movie["director"] = payload.director.strip()
    if payload.overview is not None:
        movie["overview"] = payload.overview.strip()

    movie["in_plex"] = compute_in_plex(movie)
    movie["availability"] = compute_availability(movie)
    if str(movie.get("media_type") or "movie") == "tv":
        movie["tv_summary"] = compute_tv_summary(movie)
    save_movies_db(db)
    return {"status": "ok", "movie": movie}


@app.post("/api/movies/{movie_id}/rematch")
def rematch_movie(movie_id: str, payload: RematchMoviePayload) -> dict[str, Any]:
    db = load_movies_db()
    movie = next((m for m in db.get("movies", []) if m.get("id") == movie_id), None)
    if movie is None:
        raise HTTPException(status_code=404, detail=f"Movie {movie_id} not found")

    mtype = payload.media_type or str(movie.get("media_type") or "movie")
    try:
        if mtype == "tv":
            details = tmdb_upc.tmdb_tv_details(payload.tmdb_id)
            movie["media_type"] = "tv"
            movie["total_seasons"] = max(int(movie.get("total_seasons") or 0), details["total_seasons"])
        else:
            details = tmdb_upc.tmdb_movie_details(payload.tmdb_id)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"TMDB error: {exc}") from exc

    movie["tmdb_id"] = details["tmdb_id"]
    movie["imdb_id"] = details["imdb_id"]
    movie["title"] = details["title"]
    movie["year"] = details["year"]
    movie["genres"] = details["genres"]
    movie["runtime"] = details["runtime"]
    movie["director"] = details["director"]
    movie["overview"] = details["overview"]

    if details.get("poster_path") and (not movie.get("custom_poster") or payload.force_poster):
        try:
            tmdb_upc.download_tmdb_poster(details["poster_path"], movie_id, refresh=True)
            movie["custom_poster"] = False
        except Exception:
            pass

    save_movies_db(db)
    return {"status": "ok", "movie": movie}


@app.post("/api/movies/{movie_id}/poster")
def upload_poster(movie_id: str, payload: PosterUploadPayload) -> dict[str, Any]:
    db = load_movies_db()
    movie = next((m for m in db.get("movies", []) if m.get("id") == movie_id), None)
    if movie is None:
        raise HTTPException(status_code=404, detail=f"Movie {movie_id} not found")

    raw_bytes: bytes | None = None
    if payload.image_data_url:
        match = re.match(r"^data:image/[^;]+;base64,(.+)$", payload.image_data_url, re.DOTALL)
        if not match:
            raise HTTPException(status_code=400, detail="Invalid base64 image data URL")
        raw_bytes = base64.b64decode(match.group(1))
    elif payload.image_url:
        resp = requests.get(payload.image_url, timeout=20)
        resp.raise_for_status()
        raw_bytes = resp.content
    else:
        raise HTTPException(status_code=400, detail="Provide image_data_url or image_url")

    width, height = save_poster_webp(raw_bytes, movie_id)
    movie["poster"] = f"images/{movie_id}.webp"
    movie["custom_poster"] = True
    save_movies_db(db)
    return {"status": "ok", "poster": movie["poster"], "width": width, "height": height}


@app.delete("/api/movies/{movie_id}")
def delete_movie(movie_id: str) -> dict[str, Any]:
    db = load_movies_db()
    movies = db.get("movies", [])
    remaining = [m for m in movies if m.get("id") != movie_id]
    if len(remaining) == len(movies):
        raise HTTPException(status_code=404, detail=f"Movie {movie_id} not found")
    db["movies"] = remaining
    for col in db.get("collections", []):
        col["movie_ids"] = [mid for mid in col.get("movie_ids", []) if str(mid) != movie_id]
        if col.get("cover_movie_id") == movie_id:
            col["cover_movie_id"] = None
    save_movies_db(db)
    return {"status": "ok", "deleted": movie_id}


def _slugify_collection_id(title: str, existing_ids: set[str]) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "collection"
    candidate = slug
    n = 2
    while candidate in existing_ids:
        candidate = f"{slug}-{n}"
        n += 1
    return candidate


def _normalize_collection_membership(
    collections: list[dict[str, Any]],
    active_id: str,
    movie_ids: list[str],
) -> list[str]:
    deduped: list[str] = []
    for raw in movie_ids:
        mid = str(raw).strip()
        if mid and mid not in deduped:
            deduped.append(mid)
    assigned = set(deduped)
    for col in collections:
        if str(col.get("id")) != active_id:
            col["movie_ids"] = [str(x) for x in col.get("movie_ids", []) if str(x) not in assigned]
    return deduped


@app.post("/api/collections")
def create_collection(payload: CollectionPayload) -> dict[str, Any]:
    title = payload.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="Collection title is required")
    db = load_movies_db()
    collections = db.setdefault("collections", [])
    existing_ids = {str(c.get("id")) for c in collections}
    col_id = _slugify_collection_id(title, existing_ids)
    col = default_collection_record(col_id, title)
    clean_ids = _normalize_collection_membership(collections, col_id, payload.movie_ids)
    col.update(
        {
            "title": title,
            "notes": payload.notes,
            "notes_public": bool(payload.notes_public),
            "cover_movie_id": payload.cover_movie_id if payload.cover_movie_id in clean_ids else None,
            "movie_ids": clean_ids,
            "hidden": bool(payload.hidden),
        }
    )
    collections.append(col)
    save_movies_db(db)
    return {"status": "ok", "collection": col}


@app.put("/api/collections/{collection_id}")
def update_collection(collection_id: str, payload: CollectionPayload) -> dict[str, Any]:
    title = payload.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="Collection title is required")
    db = load_movies_db()
    collections = db.setdefault("collections", [])
    col = next((c for c in collections if str(c.get("id")) == collection_id), None)
    if col is None:
        raise HTTPException(status_code=404, detail=f"Collection {collection_id} not found")
    clean_ids = _normalize_collection_membership(collections, collection_id, payload.movie_ids)
    col.update(
        {
            "title": title,
            "notes": payload.notes,
            "notes_public": bool(payload.notes_public),
            "cover_movie_id": payload.cover_movie_id if payload.cover_movie_id in clean_ids else None,
            "movie_ids": clean_ids,
            "hidden": bool(payload.hidden),
        }
    )
    save_movies_db(db)
    return {"status": "ok", "collection": col}


@app.delete("/api/collections/{collection_id}")
def delete_collection(collection_id: str) -> dict[str, Any]:
    db = load_movies_db()
    collections = db.setdefault("collections", [])
    before = len(collections)
    db["collections"] = [c for c in collections if str(c.get("id")) != collection_id]
    if len(db["collections"]) == before:
        raise HTTPException(status_code=404, detail=f"Collection {collection_id} not found")
    save_movies_db(db)
    return {"status": "ok", "deleted": collection_id}


@app.post("/api/plex/sync")
def trigger_plex_sync() -> dict[str, Any]:
    try:
        summary = plex_sync.sync_plex()
        return {"status": "ok", "summary": summary}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.put("/api/config")
def update_config(payload: ConfigUpdatePayload) -> dict[str, Any]:
    cfg = load_config()
    if payload.tmdb_api_key is not None and payload.tmdb_api_key.strip():
        cfg["tmdb_api_key"] = payload.tmdb_api_key.strip()
    if payload.upc_api_provider is not None:
        cfg["upc_api_provider"] = payload.upc_api_provider.strip() or "upcitemdb"
    if payload.upc_api_url is not None:
        cfg["upc_api_url"] = payload.upc_api_url.strip()
    if payload.upc_api_key is not None and payload.upc_api_key.strip():
        cfg["upc_api_key"] = payload.upc_api_key.strip()
    if payload.plex_url is not None:
        cfg["plex_url"] = payload.plex_url.strip().rstrip("/")
    if payload.plex_token is not None and payload.plex_token.strip():
        cfg["plex_token"] = payload.plex_token.strip()
    if payload.plex_verify_ssl is not None:
        cfg["plex_verify_ssl"] = bool(payload.plex_verify_ssl)
    if payload.plex_movie_libraries is not None:
        cfg["plex_movie_libraries"] = [s.strip() for s in payload.plex_movie_libraries if s.strip()]
    if payload.gcs_bucket is not None:
        cfg["gcs_bucket"] = payload.gcs_bucket.strip()
    if payload.gcs_prefix is not None:
        cfg["gcs_prefix"] = payload.gcs_prefix.strip()
    if payload.site_url is not None:
        cfg["site_url"] = payload.site_url.strip()
    if payload.home_url is not None:
        cfg["home_url"] = payload.home_url.strip()
    if payload.site_title is not None:
        cfg["site_title"] = payload.site_title.strip() or "Movie Shelf"

    save_json(CONFIG_PATH, cfg)
    return {"status": "ok", "config": _public_config_summary(cfg)}


@app.post("/api/build-preview")
def trigger_build_preview() -> dict[str, Any]:
    try:
        summary = publish.build_public_site()
        return {"status": "ok", "summary": summary}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/publish")
def trigger_publish(payload: PublishPayload | None = None) -> dict[str, Any]:
    opts = payload or PublishPayload()
    try:
        result = publish.publish_site(dry_run=opts.dry_run, build_only=False)
        return {"status": "ok", "result": result}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


app.mount("/images", StaticFiles(directory=str(IMAGES_DIR)), name="images")
app.mount("/preview/images", StaticFiles(directory=str(IMAGES_DIR)), name="preview_images")
app.mount("/preview", StaticFiles(directory=str(SITE_DIR), html=True), name="preview")


if __name__ == "__main__":
    cfg = load_config()
    parser = argparse.ArgumentParser(description="Movie Shelf local admin server.")
    parser.add_argument("--host", default=os.environ.get("ADMIN_HOST") or cfg.get("admin_host", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("ADMIN_PORT") or cfg.get("admin_port", 8001)))
    parser.add_argument("--ssl-certfile", default="")
    parser.add_argument("--ssl-keyfile", default="")
    args = parser.parse_args()

    kwargs: dict[str, Any] = {
        "host": args.host,
        "port": args.port,
        "reload": False,
    }
    cert_file = args.ssl_certfile or (str(ensure_ssl_cert.CERT_PATH) if ensure_ssl_cert.CERT_PATH.exists() else "")
    key_file = args.ssl_keyfile or (str(ensure_ssl_cert.KEY_PATH) if ensure_ssl_cert.KEY_PATH.exists() else "")
    if cert_file and key_file:
        kwargs["ssl_certfile"] = cert_file
        kwargs["ssl_keyfile"] = key_file

    if sys.platform == "win32":
        kwargs["timeout_graceful_shutdown"] = 1
        config = uvicorn.Config(app, **kwargs)
        server = uvicorn.Server(config)
        loop = asyncio.SelectorEventLoop()
        asyncio.set_event_loop(loop)

        async def _serve_with_win_sigint() -> None:
            def _on_sigint(_signum: int, _frame: Any) -> None:
                if server.should_exit:
                    server.force_exit = True
                    os._exit(0)
                server.should_exit = True

            signal.signal(signal.SIGINT, _on_sigint)
            if hasattr(signal, "SIGBREAK"):
                signal.signal(signal.SIGBREAK, _on_sigint)

            async def _wakeup() -> None:
                while not server.should_exit:
                    await asyncio.sleep(0.25)

            wake_task = asyncio.create_task(_wakeup())
            try:
                await server.serve()
            finally:
                wake_task.cancel()

        try:
            loop.run_until_complete(_serve_with_win_sigint())
        except KeyboardInterrupt:
            pass
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            loop.close()
    else:
        uvicorn.run(app, **kwargs)
