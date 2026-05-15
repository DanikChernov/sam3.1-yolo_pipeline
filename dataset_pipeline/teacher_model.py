from __future__ import annotations

import json
import logging
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dataset_pipeline.config import PipelineConfig, TeacherConfig

LOGGER = logging.getLogger(__name__)


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class TeacherInstance:
    class_name: str
    confidence: float
    bbox_xyxy: tuple[float, float, float, float] | None = None
    polygon: list[tuple[float, float]] | None = None
    area: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        if self.polygon is not None:
            payload["polygon"] = [[float(x), float(y)] for x, y in self.polygon]
        if self.bbox_xyxy is not None:
            payload["bbox_xyxy"] = [float(value) for value in self.bbox_xyxy]
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "TeacherInstance":
        polygon = payload.get("polygon")
        bbox = payload.get("bbox_xyxy")
        return cls(
            class_name=str(payload["class_name"]),
            confidence=float(payload["confidence"]),
            bbox_xyxy=tuple(float(value) for value in bbox) if bbox is not None else None,
            polygon=[(float(x), float(y)) for x, y in polygon] if polygon is not None else None,
            area=float(payload["area"]) if payload.get("area") is not None else None,
            metadata=dict(payload.get("metadata", {})),
        )


@dataclass
class TeacherImagePrediction:
    image_id: str
    image_path: Path
    source_type: str
    group_key: str
    width: int
    height: int
    source_path: str
    predictions: list[TeacherInstance] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "image_id": self.image_id,
            "image_path": str(self.image_path),
            "source_type": self.source_type,
            "group_key": self.group_key,
            "width": self.width,
            "height": self.height,
            "source_path": self.source_path,
            "metadata": self.metadata,
            "predictions": [prediction.to_dict() for prediction in self.predictions],
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "TeacherImagePrediction":
        return cls(
            image_id=str(payload["image_id"]),
            image_path=Path(payload["image_path"]),
            source_type=str(payload["source_type"]),
            group_key=str(payload["group_key"]),
            width=int(payload["width"]),
            height=int(payload["height"]),
            source_path=str(payload.get("source_path", payload["image_path"])),
            metadata=dict(payload.get("metadata", {})),
            predictions=[TeacherInstance.from_dict(item) for item in payload.get("predictions", [])],
        )


class TeacherModel(ABC):
    def __init__(self, config: TeacherConfig) -> None:
        self.config = config

    @abstractmethod
    def predict(self, image_record: dict[str, Any]) -> TeacherImagePrediction:
        raise NotImplementedError


def create_teacher_model(config: TeacherConfig) -> TeacherModel:
    if config.backend in {"sam3", "generic", "ultralytics_seg"}:
        from dataset_pipeline.sam3_teacher import Sam3TeacherModel

        return Sam3TeacherModel(config)
    raise ValueError(f"Unsupported teacher backend: {config.backend}")


def _load_manifest_items(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return list(json.loads(path.read_text(encoding="utf-8")).get("items", []))


def _build_image_records(config: PipelineConfig) -> list[dict[str, Any]]:
    image_records: list[dict[str, Any]] = []

    if "raw_images" in config.teacher.source_sets:
        ingest_items = _load_manifest_items(config.ingest_manifest_path)
        for item in ingest_items:
            if item.get("include") and item.get("media_type") == "image":
                image_records.append(
                    {
                        "image_id": item["asset_id"],
                        "image_path": item["stored_path"],
                        "source_type": "raw_image",
                        "group_key": item["asset_id"],
                        "source_path": item["source_path"],
                        "metadata": {"sha1": item["sha1"]},
                    }
                )

    if "frames" in config.teacher.source_sets:
        for item in _load_manifest_items(config.frame_manifest_path):
            image_records.append(
                {
                    "image_id": item["frame_id"],
                    "image_path": item["image_path"],
                    "source_type": item["source_type"],
                    "group_key": item["group_key"],
                    "source_path": item["source_video_source_path"],
                    "metadata": {
                        "frame_index": item["frame_index"],
                        "timestamp_seconds": item["timestamp_seconds"],
                        "source_video_path": item["source_video_path"],
                    },
                }
            )

    image_records.sort(key=lambda item: item["image_id"])
    return image_records


def run_teacher_inference(config: PipelineConfig) -> dict[str, Any]:
    image_records = _build_image_records(config)
    if not image_records:
        LOGGER.warning("No images available for teacher inference.")
        manifest = {
            "generated_at": _iso_now(),
            "config_path": str(config.config_path),
            "dry_run": config.dry_run,
            "counts": {"candidates": 0, "written": 0},
            "items": [],
        }
        if not config.dry_run:
            config.paths.manifests_dir.mkdir(parents=True, exist_ok=True)
            config.teacher_manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
        return manifest

    if not config.dry_run:
        config.ensure_directories()

    teacher = None if config.dry_run else create_teacher_model(config.teacher)
    written = 0
    failed = 0
    items: list[dict[str, Any]] = []

    for image_record in image_records:
        output_path = config.paths.teacher_outputs_dir / f"{image_record['image_id']}.json"
        if output_path.exists() and config.teacher.skip_existing:
            LOGGER.info("Skipping existing teacher output: %s", output_path)
            items.append({"image_id": image_record["image_id"], "output_path": str(output_path), "status": "skipped_existing"})
            continue

        if config.dry_run:
            LOGGER.info("Dry-run teacher inference: %s", image_record["image_path"])
            items.append({"image_id": image_record["image_id"], "output_path": str(output_path), "status": "planned"})
            continue

        try:
            prediction = teacher.predict(image_record)
            output_path.write_text(json.dumps(prediction.to_dict(), indent=2, sort_keys=True), encoding="utf-8")
            items.append({"image_id": image_record["image_id"], "output_path": str(output_path), "status": "written"})
            written += 1
        except Exception as exc:
            failed += 1
            items.append(
                {
                    "image_id": image_record["image_id"],
                    "output_path": str(output_path),
                    "status": "error",
                    "error": str(exc),
                }
            )
            LOGGER.exception("Teacher inference failed for %s: %s", image_record["image_path"], exc)

    manifest = {
        "generated_at": _iso_now(),
        "config_path": str(config.config_path),
        "dry_run": config.dry_run,
        "counts": {"candidates": len(image_records), "written": written, "failed": failed},
        "items": items,
    }
    if not config.dry_run:
        config.teacher_manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    LOGGER.info("Teacher inference complete. Candidates: %d, outputs written: %d", len(image_records), written)
    return manifest
