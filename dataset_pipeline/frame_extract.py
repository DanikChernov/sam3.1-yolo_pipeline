from __future__ import annotations

import json
import logging
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dataset_pipeline.config import PipelineConfig

LOGGER = logging.getLogger(__name__)


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_ingest_videos(config: PipelineConfig) -> list[dict[str, Any]]:
    if not config.ingest_manifest_path.exists():
        raise FileNotFoundError(f"Ingest manifest not found: {config.ingest_manifest_path}")
    payload = json.loads(config.ingest_manifest_path.read_text(encoding="utf-8"))
    return [item for item in payload.get("items", []) if item.get("include") and item.get("media_type") == "video"]


def _write_manifest(path: Path, payload: dict[str, Any], dry_run: bool) -> None:
    if dry_run:
        LOGGER.info("Dry-run enabled. Frame manifest not written: %s", path)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


def _should_capture_by_fps(frame_index: int, source_fps: float, target_fps: float) -> bool:
    if source_fps <= 0:
        return frame_index == 0
    interval = max(int(round(source_fps / target_fps)), 1)
    return frame_index % interval == 0


def extract_frames(config: PipelineConfig) -> dict[str, Any]:
    if not config.frame_extract.enabled:
        LOGGER.info("Frame extraction disabled in config.")
        manifest = {"generated_at": _iso_now(), "dry_run": config.dry_run, "counts": {"videos": 0, "frames": 0}, "items": []}
        _write_manifest(config.frame_manifest_path, manifest, config.dry_run)
        return manifest

    if not config.ingest_manifest_path.exists():
        if config.dry_run:
            LOGGER.warning("Dry-run frame extraction skipped because ingest manifest does not exist yet: %s", config.ingest_manifest_path)
            return {"generated_at": _iso_now(), "dry_run": True, "counts": {"videos": 0, "frames": 0}, "items": []}
        raise FileNotFoundError(f"Ingest manifest not found: {config.ingest_manifest_path}")

    try:
        import cv2
    except ImportError as exc:
        raise RuntimeError("OpenCV is required for frame extraction. Install opencv-python-headless.") from exc

    if not config.dry_run:
        config.ensure_directories()

    video_records = _load_ingest_videos(config)
    counts = Counter()
    errors: list[dict[str, Any]] = []
    frame_records: list[dict[str, Any]] = []

    for video_record in video_records:
        video_path = Path(video_record["stored_path"])
        capture = cv2.VideoCapture(str(video_path))
        try:
            if not capture.isOpened():
                LOGGER.error("Failed to open video for frame extraction: %s", video_path)
                counts["video_errors"] += 1
                errors.append({"video_path": str(video_path), "error": "failed_to_open_video"})
                continue

            counts["videos"] += 1
            source_fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
            frame_index = 0
            frames_written = 0
            video_dir = config.paths.frames_dir / video_record["asset_id"]

            while True:
                success, frame = capture.read()
                if not success:
                    break

                take_frame = False
                if config.frame_extract.every_n_frames is not None:
                    take_frame = frame_index % config.frame_extract.every_n_frames == 0
                elif config.frame_extract.fps is not None:
                    take_frame = _should_capture_by_fps(frame_index, source_fps, config.frame_extract.fps)

                if take_frame:
                    timestamp_seconds = (frame_index / source_fps) if source_fps > 0 else 0.0
                    frame_id = f"{video_record['asset_id']}_{frame_index:06d}"
                    frame_path = video_dir / f"{frame_id}{config.frame_extract.image_extension}"
                    frame_record = {
                        "frame_id": frame_id,
                        "image_path": str(frame_path),
                        "source_type": "frame",
                        "group_key": video_record["asset_id"],
                        "source_video_path": video_record["stored_path"],
                        "source_video_source_path": video_record["source_path"],
                        "source_video_asset_id": video_record["asset_id"],
                        "frame_index": frame_index,
                        "timestamp_seconds": round(timestamp_seconds, 6),
                    }
                    frame_records.append(frame_record)
                    counts["frames"] += 1
                    frames_written += 1

                    if not config.dry_run:
                        if frame_path.exists() and config.frame_extract.skip_existing:
                            LOGGER.debug("Skipping existing frame: %s", frame_path)
                        else:
                            frame_path.parent.mkdir(parents=True, exist_ok=True)
                            params = [int(cv2.IMWRITE_JPEG_QUALITY), config.frame_extract.jpeg_quality]
                            wrote = cv2.imwrite(str(frame_path), frame, params)
                            if not wrote:
                                raise RuntimeError(f"OpenCV failed to write extracted frame: {frame_path}")

                    if config.frame_extract.max_frames_per_video is not None and frames_written >= config.frame_extract.max_frames_per_video:
                        break

                frame_index += 1
        except Exception as exc:
            counts["errors"] += 1
            errors.append({"video_path": str(video_path), "error": str(exc)})
            LOGGER.exception("Frame extraction failed for %s: %s", video_path, exc)
        finally:
            capture.release()

    manifest = {
        "generated_at": _iso_now(),
        "config_path": str(config.config_path),
        "dry_run": config.dry_run,
        "counts": dict(counts),
        "errors": errors,
        "items": frame_records,
    }
    _write_manifest(config.frame_manifest_path, manifest, config.dry_run)
    LOGGER.info("Frame extraction complete. Videos processed: %d, frames selected: %d", counts["videos"], counts["frames"])
    return manifest
