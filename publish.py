"""Build stripped public site/movies.json and rsync static bundle to GCS."""

from __future__ import annotations

import argparse
import shutil
import subprocess
from typing import Any

from storage import (
    IMAGES_DIR,
    SITE_DIR,
    SITE_MOVIES_PATH,
    build_public_payload,
    ensure_directories,
    load_config,
    load_movies_db,
    save_json,
    save_movies_db,
    utc_now_iso,
)


def build_public_site() -> dict[str, Any]:
    """Generate stripped site/movies.json and return build summary."""
    ensure_directories()
    payload = build_public_payload()
    save_json(SITE_MOVIES_PATH, payload)
    return {
        "generated_at": payload["generated_at"],
        "public_movies": len(payload["movies"]),
        "genres_count": len(payload["genres"]),
        "output_path": str(SITE_MOVIES_PATH),
    }


def _gcs_target(bucket: str, prefix: str, suffix: str = "") -> str:
    clean_bucket = bucket.rstrip("/")
    clean_prefix = prefix.strip("/")
    parts = [clean_bucket]
    if clean_prefix:
        parts.append(clean_prefix)
    if suffix:
        parts.append(suffix.strip("/"))
    return "/".join(parts) + "/"


def build_rsync_commands(
    cfg: dict[str, Any],
    dry_run: bool = False,
) -> list[list[str]]:
    """Construct gcloud storage rsync commands for site/ and images/."""
    gcloud_exe = shutil.which("gcloud") or "gcloud"
    bucket = str(cfg.get("gcs_bucket") or "").strip()
    if not bucket or bucket == "gs://your-bucket-name":
        raise ValueError("gcs_bucket is not configured in config.json")
    prefix = cfg.get("gcs_prefix", "movies/")

    site_dest = _gcs_target(bucket, prefix)
    images_dest = _gcs_target(bucket, prefix, "images")

    site_cmd = [
        gcloud_exe,
        "storage",
        "rsync",
        "--recursive",
        "--delete-unmatched-destination-objects",
        "--exclude=^images/",
        "--cache-control=public, max-age=60",
    ]
    if dry_run:
        site_cmd.append("--dry-run")
    site_cmd.extend([str(SITE_DIR), site_dest])

    images_cmd = [
        gcloud_exe,
        "storage",
        "rsync",
        "--recursive",
        "--delete-unmatched-destination-objects",
        "--cache-control=public, max-age=31536000, immutable",
    ]
    if dry_run:
        images_cmd.append("--dry-run")
    images_cmd.extend([str(IMAGES_DIR), images_dest])

    return [site_cmd, images_cmd]


def publish_site(dry_run: bool = False, build_only: bool = False) -> dict[str, Any]:
    """Build stripped site/movies.json and optionally rsync site/ and images/ to GCS."""
    build_summary = build_public_site()
    if build_only:
        return {
            **build_summary,
            "published": False,
            "dry_run": dry_run,
            "commands": [],
        }

    gcloud_exe = shutil.which("gcloud")
    if not gcloud_exe:
        raise FileNotFoundError(
            "gcloud CLI not found on PATH. Install Google Cloud SDK and authenticate with `gcloud auth login`."
        )

    cfg = load_config()
    commands = build_rsync_commands(cfg, dry_run=dry_run)
    outputs: list[dict[str, Any]] = []

    for cmd in commands:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
        )
        outputs.append(
            {
                "command": " ".join(cmd),
                "returncode": proc.returncode,
                "stdout": proc.stdout.strip(),
                "stderr": proc.stderr.strip(),
            }
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"gcloud storage rsync failed (exit {proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}"
            )

    if not dry_run:
        db = load_movies_db()
        db.setdefault("meta", {})["last_publish"] = utc_now_iso()
        save_movies_db(db, touch_modified=False)

    return {
        **build_summary,
        "published": not dry_run,
        "dry_run": dry_run,
        "site_url": cfg.get("site_url", ""),
        "outputs": outputs,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Build public static movie site and rsync to GCS.")
    parser.add_argument("--dry-run", action="store_true", help="Run gcloud storage rsync with --dry-run")
    parser.add_argument("--build-only", action="store_true", help="Only generate site/movies.json without syncing")
    args = parser.parse_args()

    result = publish_site(dry_run=args.dry_run, build_only=args.build_only)
    print(f"Built {result['public_movies']} public movies -> {result['output_path']}")
    for out in result.get("outputs", []):
        print(f"$ {out['command']}")
        if out["stdout"]:
            print(out["stdout"])
        if out["stderr"]:
            print(out["stderr"])


if __name__ == "__main__":
    main()
