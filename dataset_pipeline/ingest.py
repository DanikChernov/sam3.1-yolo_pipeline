from __future__ import annotations

import hashlib
import json
import logging
import shutil
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from dataset_pipeline.config import PipelineConfig

LOGGER = logging.getLogger(__name__)


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha1_for_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _iter_candidate_files(path: Path, recursive: bool) -> Iterable[Path]:
    if path.is_file():
        yield path
        return
    if not path.exists():
        LOGGER.warning("Input path does not exist and will be skipped: %s", path)
        return
    pattern = "**/*" if recursive else "*"
    for candidate in path.glob(pattern):
        if candidate.is_file():
            yield candidate


def _classify_media_type(path: Path, config: PipelineConfig) -> str | None:
    suffix = path.suffix.lower()
    if suffix in config.ingest.image_extensions:
        return "image"
    if suffix in config.ingest.video_extensions:
        return "video"
    return None


def _destination_for(path: Path, media_type: str, asset_id: str, config: PipelineConfig) -> Path:
    destination_dir = config.paths.raw_images_dir if media_type == "image" else config.paths.raw_videos_dir
    filename = f"{path.stem}_{asset_id[:8]}{path.suffix.lower()}"
    return destination_dir / filename


def _write_manifest(path: Path, payload: dict[str, Any], dry_run: bool) -> None:
    if dry_run:
        LOGGER.info("Dry-run enabled. Manifest not written: %s", path)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


def ingest_sources(config: PipelineConfig) -> dict[str, Any]:
    LOGGER.info("Starting ingest from %d configured input path(s).", len(config.ingest.input_paths))
    if not config.dry_run:
        config.ensure_directories()

    records: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    counts = Counter()
    known_hashes: dict[str, dict[str, Any]] = {}

    for root in config.ingest.input_paths:
        for source_path in _iter_candidate_files(root, config.ingest.recursive):
            media_type = _classify_media_type(source_path, config)
            if media_type is None:
                counts["unsupported"] += 1
                continue

            try:
                sha1 = _sha1_for_file(source_path)
                if sha1 in known_hashes:
                    duplicate_record = known_hashes[sha1]
                    record = {
                        "asset_id": duplicate_record["asset_id"],
                        "status": "duplicate",
                        "duplicate_of": duplicate_record["source_path"],
                        "media_type": media_type,
                        "source_path": str(source_path.resolve()),
                        "stored_path": duplicate_record["stored_path"],
                        "sha1": sha1,
                        "include": False,
                    }
                    records.append(record)
                    counts["duplicates"] += 1
                    continue

                asset_id = sha1[:16]
                destination = _destination_for(source_path, media_type, asset_id, config)
                record = {
                    "asset_id": asset_id,
                    "status": "planned" if config.dry_run else "ingested",
                    "duplicate_of": None,
                    "media_type": media_type,
                    "source_path": str(source_path.resolve()),
                    "stored_path": str(destination),
                    "sha1": sha1,
                    "include": True,
                }
                known_hashes[sha1] = record
                records.append(record)
                counts[f"{media_type}s"] += 1

                if config.dry_run:
                    LOGGER.info("Dry-run ingest: %s -> %s", source_path, destination)
                    continue

                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source_path, destination)
            except Exception as exc:
                counts["errors"] += 1
                error_payload = {
                    "source_path": str(source_path.resolve()),
                    "media_type": media_type,
                    "error": str(exc),
                }
                errors.append(error_payload)
                LOGGER.exception("Failed to ingest %s: %s", source_path, exc)

    manifest = {
        "generated_at": _iso_now(),
        "config_path": str(config.config_path),
        "dry_run": config.dry_run,
        "counts": dict(counts),
        "errors": errors,
        "items": records,
    }
    _write_manifest(config.ingest_manifest_path, manifest, config.dry_run)
    LOGGER.info(
        "Ingest complete. Images: %d, videos: %d, duplicates: %d, unsupported: %d",
        counts["images"],
        counts["videos"],
        counts["duplicates"],
        counts["unsupported"],
    )
    return manifest
