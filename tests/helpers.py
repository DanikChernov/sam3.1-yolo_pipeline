from __future__ import annotations

import sys
import textwrap
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import yaml


def create_test_image(path: Path, color: tuple[int, int, int] = (255, 255, 255), size: tuple[int, int] = (64, 64)) -> None:
    image = np.zeros((size[1], size[0], 3), dtype=np.uint8)
    image[:, :] = color
    wrote = cv2.imwrite(str(path), image)
    if not wrote:
        raise RuntimeError(f"Failed to create test image: {path}")


def create_test_video(path: Path, frame_count: int = 5, size: tuple[int, int] = (64, 64), fps: float = 5.0) -> None:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, size)
    if not writer.isOpened():
        raise RuntimeError(f"Failed to create test video: {path}")
    try:
        for index in range(frame_count):
            frame = np.full((size[1], size[0], 3), index * 20, dtype=np.uint8)
            writer.write(frame)
    finally:
        writer.release()


def write_teacher_module(root: Path, module_name: str, source: str) -> str:
    module_path = root / f"{module_name}.py"
    module_path.write_text(textwrap.dedent(source).strip() + "\n", encoding="utf-8")
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    return f"{module_name}:create_predictor"


def write_config(
    path: Path,
    *,
    raw_input_dir: Path,
    workspace_dir: Path,
    teacher_factory: str,
    teacher_source_sets: list[str] | None = None,
    extra_config: dict[str, Any] | None = None,
) -> None:
    config: dict[str, Any] = {
        "dry_run": False,
        "paths": {
            "workspace_dir": str(workspace_dir),
        },
        "ingest": {
            "input_paths": [str(raw_input_dir)],
        },
        "frame_extract": {
            "enabled": True,
            "every_n_frames": 2,
            "fps": None,
            "image_extension": ".jpg",
        },
        "teacher": {
            "backend": "sam3",
            "model_name": "sam3",
            "predictor_factory": teacher_factory,
            "predict_method": "predict",
            "device": "auto",
            "source_sets": teacher_source_sets or ["raw_images", "frames"],
            "output_masks": True,
            "output_boxes": True,
            "skip_existing": False,
            "init_kwargs": {},
            "predict_kwargs": {},
        },
        "filters": {
            "classes": ["person", "vehicle"],
            "class_map": {"car": "vehicle"},
            "default_confidence_threshold": 0.1,
            "class_confidence_thresholds": {},
            "min_area_pixels": 10,
            "nms_iou_threshold": None,
            "allow_empty_labels": False,
            "min_polygon_points": 3,
            "clip_boxes": True,
        },
        "split": {
            "train": 0.5,
            "val": 0.25,
            "test": 0.25,
            "seed": 7,
            "group_by_source": True,
        },
        "export": {
            "task": "both",
            "dataset_name": "midnight_teacher_dataset",
            "dataset_yaml_name": "dataset.yaml",
            "segmentation_fallback_to_bbox": True,
            "copy_images": True,
            "clean_task_directories": True,
        },
        "logging": {
            "level": "INFO",
            "log_to_console": False,
        },
    }
    _deep_update(config, extra_config or {})
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")


def _deep_update(target: dict[str, Any], updates: dict[str, Any]) -> None:
    for key, value in updates.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _deep_update(target[key], value)
        else:
            target[key] = value
