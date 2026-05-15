from __future__ import annotations

import json
import logging
import os
import shutil
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from dataset_pipeline.config import PipelineConfig
from dataset_pipeline.label_convert import bbox_to_polygon, yolo_detection_line, yolo_segmentation_line
from dataset_pipeline.quality_filter import SampleFilterResult, apply_quality_filters, summarize_filter_results
from dataset_pipeline.report import write_report
from dataset_pipeline.split_dataset import split_samples
from dataset_pipeline.teacher_model import TeacherImagePrediction

LOGGER = logging.getLogger(__name__)


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_teacher_predictions(config: PipelineConfig) -> tuple[list[TeacherImagePrediction], list[dict[str, Any]]]:
    if not config.paths.teacher_outputs_dir.exists():
        raise FileNotFoundError(f"Teacher outputs directory not found: {config.paths.teacher_outputs_dir}")

    predictions: list[TeacherImagePrediction] = []
    errors: list[dict[str, Any]] = []
    for path in sorted(config.paths.teacher_outputs_dir.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            predictions.append(TeacherImagePrediction.from_dict(payload))
        except Exception as exc:
            errors.append({"teacher_output_path": str(path), "error": str(exc)})
            LOGGER.exception("Failed to load teacher output %s: %s", path, exc)
    return predictions, errors


def _copy_or_link_image(source: Path, destination: Path, copy_images: bool) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        return
    if copy_images:
        shutil.copy2(source, destination)
        return
    try:
        os.link(source, destination)
    except OSError:
        shutil.copy2(source, destination)


def _sample_to_export_record(result: SampleFilterResult) -> dict[str, Any]:
    return {
        "sample_id": result.sample_id,
        "image_path": result.image_path,
        "group_key": result.group_key,
        "width": result.width,
        "height": result.height,
        "source_type": result.source_type,
        "source_path": result.source_path,
        "annotations": result.accepted_annotations,
        "rejected_annotations": result.rejected_annotations,
    }


def generate_dataset_yaml_data(dataset_root: Path, class_names: tuple[str, ...]) -> dict[str, Any]:
    return {
        "path": str(dataset_root),
        "train": "images/train",
        "val": "images/val",
        "test": "images/test",
        "nc": len(class_names),
        "names": list(class_names),
    }


def write_dataset_yaml(dataset_root: Path, yaml_name: str, class_names: tuple[str, ...], dry_run: bool) -> Path:
    yaml_path = dataset_root / yaml_name
    if dry_run:
        LOGGER.info("Dry-run enabled. dataset.yaml not written: %s", yaml_path)
        return yaml_path
    dataset_root.mkdir(parents=True, exist_ok=True)
    yaml_path.write_text(yaml.safe_dump(generate_dataset_yaml_data(dataset_root, class_names), sort_keys=False), encoding="utf-8")
    return yaml_path


def _label_lines_for_task(sample: dict[str, Any], task: str, config: PipelineConfig) -> list[str]:
    lines: list[str] = []
    for annotation in sample["annotations"]:
        if task == "detect":
            lines.append(yolo_detection_line(annotation.class_id, annotation.bbox_xyxy, sample["width"], sample["height"]))
            continue

        polygon = annotation.polygon
        if polygon is None and config.export.segmentation_fallback_to_bbox:
            polygon = bbox_to_polygon(annotation.bbox_xyxy)
        if polygon is None:
            continue
        lines.append(yolo_segmentation_line(annotation.class_id, polygon, sample["width"], sample["height"]))
    return lines


def _write_label_file(path: Path, lines: list[str], dry_run: bool) -> None:
    if dry_run:
        LOGGER.info("Dry-run enabled. Label file not written: %s", path)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def _prepare_task_root(config: PipelineConfig, task: str) -> Path:
    return config.task_export_root(task)


def _ensure_within_directory(path: Path, root: Path) -> None:
    resolved_path = path.resolve()
    resolved_root = root.resolve()
    if not resolved_path.is_relative_to(resolved_root):
        raise ValueError(f"Refusing to operate outside export root. Path: {resolved_path}, root: {resolved_root}")


def _reset_task_root(task_root: Path, export_root: Path) -> None:
    _ensure_within_directory(task_root, export_root)
    if task_root.exists():
        shutil.rmtree(task_root)


def export_yolo_dataset(config: PipelineConfig) -> dict[str, Any]:
    if config.dry_run and not config.paths.teacher_outputs_dir.exists():
        LOGGER.warning(
            "Dry-run YOLO export skipped because teacher outputs do not exist yet: %s",
            config.paths.teacher_outputs_dir,
        )
        return {
            "generated_at": _iso_now(),
            "config_path": str(config.config_path),
            "dry_run": True,
            "teacher_outputs_dir": str(config.paths.teacher_outputs_dir),
            "filter_summary": {},
            "total_teacher_outputs": 0,
            "accepted_samples": 0,
            "rejected_samples": [],
            "splits": {"train": 0, "val": 0, "test": 0},
            "tasks": {},
            "output_paths": {
                "export_dir": str(config.paths.export_dir),
                "report_json": str(config.report_json_path),
                "report_markdown": str(config.report_markdown_path),
            },
        }

    teacher_predictions, teacher_output_errors = _load_teacher_predictions(config)
    filter_results = [apply_quality_filters(prediction, config) for prediction in teacher_predictions]
    kept_samples = [_sample_to_export_record(result) for result in filter_results if not result.sample_rejected]
    split_map = split_samples(
        kept_samples,
        train_ratio=config.split.train,
        val_ratio=config.split.val,
        test_ratio=config.split.test,
        seed=config.split.seed,
        group_by_source=config.split.group_by_source,
    )

    if not config.dry_run:
        config.ensure_directories()

    task_summaries: dict[str, Any] = {}
    export_errors: list[dict[str, Any]] = []
    rejected_samples = [
        {"sample_id": result.sample_id, "reason": result.sample_rejection_reason}
        for result in filter_results
        if result.sample_rejected
    ]

    for task in config.requested_export_tasks:
        dataset_root = _prepare_task_root(config, task)
        if not config.dry_run and config.export.clean_task_directories:
            _reset_task_root(dataset_root, config.paths.export_dir)
        labels_written = 0
        images_linked = 0
        task_split_counts = {}
        per_class_counts = Counter()

        for split_name, samples in split_map.items():
            exported_samples = 0
            images_dir = dataset_root / "images" / split_name
            labels_dir = dataset_root / "labels" / split_name
            if not config.dry_run:
                images_dir.mkdir(parents=True, exist_ok=True)
                labels_dir.mkdir(parents=True, exist_ok=True)

            for sample in samples:
                source_image = Path(sample["image_path"])
                target_image = images_dir / f"{sample['sample_id']}{source_image.suffix.lower()}"
                label_path = labels_dir / f"{sample['sample_id']}.txt"
                try:
                    label_lines = _label_lines_for_task(sample, task, config)

                    if task == "segment" and not label_lines and not config.filters.allow_empty_labels:
                        rejected_samples.append({"sample_id": sample["sample_id"], "reason": "no_segmentation_geometry"})
                        continue

                    if not config.dry_run:
                        _copy_or_link_image(source_image, target_image, config.export.copy_images)
                        images_linked += 1
                    _write_label_file(label_path, label_lines, config.dry_run)
                    labels_written += 1
                    exported_samples += 1
                    per_class_counts.update(annotation.class_name for annotation in sample["annotations"])
                except Exception as exc:
                    export_errors.append(
                        {
                            "task": task,
                            "split": split_name,
                            "sample_id": sample["sample_id"],
                            "image_path": str(source_image),
                            "error": str(exc),
                        }
                    )
                    LOGGER.exception("Failed to export sample %s for task %s: %s", sample["sample_id"], task, exc)
            task_split_counts[split_name] = exported_samples

        dataset_yaml_path = write_dataset_yaml(dataset_root, config.export.dataset_yaml_name, config.filters.classes, config.dry_run)
        task_summaries[task] = {
            "dataset_root": str(dataset_root),
            "dataset_yaml": str(dataset_yaml_path),
            "labels_written": labels_written,
            "images_materialized": images_linked,
            "split_counts": task_split_counts,
            "class_distribution": dict(per_class_counts),
        }

    summary = {
        "generated_at": _iso_now(),
        "config_path": str(config.config_path),
        "dry_run": config.dry_run,
        "teacher_outputs_dir": str(config.paths.teacher_outputs_dir),
        "teacher_output_errors": teacher_output_errors,
        "filter_summary": summarize_filter_results(filter_results),
        "total_teacher_outputs": len(teacher_predictions),
        "accepted_samples": len(kept_samples),
        "rejected_samples": rejected_samples,
        "export_errors": export_errors,
        "splits": {name: len(items) for name, items in split_map.items()},
        "tasks": task_summaries,
        "output_paths": {
            "export_dir": str(config.paths.export_dir),
            "report_json": str(config.report_json_path),
            "report_markdown": str(config.report_markdown_path),
        },
    }

    if not config.dry_run:
        config.export_manifest_path.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
        write_report(summary, config.report_json_path, config.report_markdown_path)

    LOGGER.info("YOLO export complete. Accepted samples: %d, tasks: %s", len(kept_samples), ", ".join(config.requested_export_tasks))
    return summary
