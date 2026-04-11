#!/usr/bin/env python3
"""
Check video artifacts for non-road-facing camera media from Samsara.

Queries video artifacts with service_date within the last 10 days that:
- Do NOT have status "failed"
- Have a retrieval_id in metadata_json

For each, queries the Samsara retrieval API and identifies media with
input != "dashcamRoadFacing". Downloads those videos to the output directory.

Usage:
    python -m scripts.check_non_road_facing -o /tmp/non_road_facing
    python -m scripts.check_non_road_facing -o ./output --days 5
    python -m scripts.check_non_road_facing -o ./output --dry-run
"""

import argparse
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv
from tqdm import tqdm

from src.db import SessionArtifacts
from src.data_models import VideoArtifact
from src.retrieval_interface_samsara import get_retrieval_media

load_dotenv()

HTTP_TIMEOUT = 120

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


def get_artifacts_with_retrieval_id(days: int):
    """Fetch non-failed artifacts with a retrieval_id from the last N days."""
    if not SessionArtifacts:
        logger.error("Database not configured (DB_CONNECTION_STRING missing).")
        return []

    db = SessionArtifacts()
    try:
        cutoff_date = (datetime.now(timezone.utc) - timedelta(days=days)).date()
        artifacts = (
            db.query(VideoArtifact)
            .filter(
                VideoArtifact.service_date >= cutoff_date,
                VideoArtifact.status != "failed",
                VideoArtifact.metadata_json["retrieval_id"].astext.isnot(None),
            )
            .all()
        )
        # Double-check retrieval_id is actually present (not just a JSON null)
        results = []
        for a in artifacts:
            meta = a.metadata_json or {}
            if meta.get("retrieval_id"):
                results.append(a)
        logger.info(
            f"Found {len(results)} artifacts with retrieval_id "
            f"(service_date >= {cutoff_date})"
        )
        return results
    except Exception as e:
        logger.error(f"Error querying artifacts: {e}")
        raise
    finally:
        db.close()


def download_media_file(url: str, dest_path: str) -> bool:
    """Download a file from url to dest_path. Returns True on success."""
    try:
        with requests.get(url, stream=True, timeout=HTTP_TIMEOUT) as resp:
            if resp.status_code != 200:
                logger.error(f"Download failed ({resp.status_code}) for {dest_path}")
                return False
            with open(dest_path, "wb") as f:
                for chunk in resp.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
        return True
    except Exception as e:
        logger.error(f"Download error for {dest_path}: {e}")
        return False


def main():
    parser = argparse.ArgumentParser(
        description="Find and download non-road-facing camera videos from Samsara"
    )
    parser.add_argument(
        "-o", "--output", required=True, help="Output directory for downloaded videos"
    )
    parser.add_argument(
        "--days",
        type=int,
        default=10,
        help="Look back this many days from today (default: 10)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Only report findings, don't download",
    )
    args = parser.parse_args()

    output_dir = Path(args.output)
    if not args.dry_run:
        output_dir.mkdir(parents=True, exist_ok=True)

    artifacts = get_artifacts_with_retrieval_id(args.days)
    if not artifacts:
        logger.info("No matching artifacts found.")
        return

    non_road_facing_count = 0
    download_count = 0

    for artifact in tqdm(artifacts, desc="Checking artifacts"):
        meta = artifact.metadata_json or {}
        retrieval_id = meta["retrieval_id"]
        business_id = artifact.business_id

        media_items = get_retrieval_media(retrieval_id, business_id)
        if not media_items:
            continue

        for item in media_items:
            camera_input = item.get("input", "unknown")
            if camera_input == "dashcamRoadFacing":
                continue

            # Found a non-road-facing media item
            non_road_facing_count += 1
            status = item.get("status", "unknown")
            vehicle_id = item.get("vehicleId", "unknown")

            logger.info(
                f"NON-ROAD-FACING: artifact_id={artifact.id}, "
                f"retrieval_id={retrieval_id}, camera={camera_input}, "
                f"status={status}, vehicle={vehicle_id}"
            )

            if args.dry_run:
                continue

            # Only download if available and has a URL
            if status != "available":
                logger.warning(
                    f"  Skipping download: status={status} (not available)"
                )
                continue

            url_info = item.get("urlInfo", {})
            url = url_info.get("url")
            if not url:
                logger.warning(f"  Skipping download: no URL in urlInfo")
                continue

            # Build filename: {artifact_id}_{camera}_{start}.mp4
            start_time = item.get("startTime", "unknown").replace(":", "-")
            filename = f"{artifact.id}_{camera_input}_{start_time}.mp4"
            dest = output_dir / filename

            if dest.exists():
                logger.info(f"  Already downloaded: {dest}")
                download_count += 1
                continue

            logger.info(f"  Downloading to {dest} ...")
            if download_media_file(url, str(dest)):
                download_count += 1
                logger.info(f"  Downloaded: {dest}")
            else:
                logger.error(f"  Failed to download: {dest}")

    print(f"\n--- Summary ---")
    print(f"Artifacts checked: {len(artifacts)}")
    print(f"Non-road-facing media found: {non_road_facing_count}")
    if not args.dry_run:
        print(f"Videos downloaded: {download_count}")


if __name__ == "__main__":
    main()
