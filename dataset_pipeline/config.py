from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import yaml

LOCAL_MODEL_FILE_SUFFIXES = {
    ".bpe",
    ".bin",
    ".ckpt",
    ".engine",
    ".json",
    ".model",
    ".onnx",
    ".pb",
    ".pt",
    ".pth",
    ".safetensors",
    ".txt",
    ".yaml",
    ".yml",
}


def _as_mapping(value: Any, section_name: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{section_name} must be a mapping/object in the YAML config.")
    return value


def _resolve_path(value: str | Path | None, base_dir: Path, default: Path | str) -> Path:
    raw_value = default if value is None else value
    path = raw_value if isinstance(raw_value, Path) else Path(str(raw_value))
    return path if path.is_absolute() else (base_dir / path).resolve()


def _looks_like_local_file_reference(value: str) -> bool:
    normalized = str(value).strip()
    if not normalized:
        return False
    path = Path(normalized)
    if path.is_absolute():
        return True
    if normalized.startswith((".", "~")):
        return True
    if "\\" in normalized:
        return True
    return path.suffix.lower() in LOCAL_MODEL_FILE_SUFFIXES


def _resolve_optional_local_file_reference(value: str | Path | None, base_dir: Path) -> str | None:
    if value is None:
        return None
    if isinstance(value, Path):
        return str(_resolve_path(value, base_dir, value))

    raw_value = str(value)
    if not _looks_like_local_file_reference(raw_value):
        return raw_value
    return str(_resolve_path(raw_value, base_dir, raw_value))


def _resolve_nested_local_references(value: Any, base_dir: Path, *, key_name: str | None = None) -> Any:
    if isinstance(value, dict):
        return {
            str(key): _resolve_nested_local_references(item, base_dir, key_name=str(key))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_resolve_nested_local_references(item, base_dir, key_name=key_name) for item in value]
    if isinstance(value, tuple):
        return tuple(_resolve_nested_local_references(item, base_dir, key_name=key_name) for item in value)
    if not isinstance(value, (str, Path)):
        return value

    normalized_key = (key_name or "").lower()
    if normalized_key.endswith(("_path", "_file")):
        return _resolve_optional_local_file_reference(value, base_dir)
    return value


def _normalize_suffixes(values: list[str] | tuple[str, ...] | None, defaults: tuple[str, ...]) -> tuple[str, ...]:
    items = defaults if values is None else tuple(values)
    normalized = []
    for item in items:
        suffix = item.lower().strip()
        if not suffix:
            continue
        normalized.append(suffix if suffix.startswith(".") else f".{suffix}")
    return tuple(dict.fromkeys(normalized))


def _normalize_string_mapping(values: dict[str, Any] | None) -> dict[str, str]:
    if not values:
        return {}
    return {str(key): str(value) for key, value in values.items()}


def _normalize_float_mapping(values: dict[str, Any] | None) -> dict[str, float]:
    if not values:
        return {}
    return {str(key): float(value) for key, value in values.items()}


@dataclass(frozen=True)
class PathsConfig:
    workspace_dir: Path
    raw_images_dir: Path
    raw_videos_dir: Path
    frames_dir: Path
    manifests_dir: Path
    teacher_outputs_dir: Path
    export_dir: Path
    reports_dir: Path
    logs_dir: Path

    @classmethod
    def from_dict(cls, values: dict[str, Any] | None, base_dir: Path) -> "PathsConfig":
        raw_values = _as_mapping(values, "paths")
        workspace_dir = _resolve_path(raw_values.get("workspace_dir"), base_dir, Path("workspace") / "dataset_pipeline")
        return cls(
            workspace_dir=workspace_dir,
            raw_images_dir=_resolve_path(raw_values.get("raw_images_dir"), base_dir, workspace_dir / "raw" / "images"),
            raw_videos_dir=_resolve_path(raw_values.get("raw_videos_dir"), base_dir, workspace_dir / "raw" / "videos"),
            frames_dir=_resolve_path(raw_values.get("frames_dir"), base_dir, workspace_dir / "derived" / "frames"),
            manifests_dir=_resolve_path(raw_values.get("manifests_dir"), base_dir, workspace_dir / "intermediate" / "manifests"),
            teacher_outputs_dir=_resolve_path(
                raw_values.get("teacher_outputs_dir"), base_dir, workspace_dir / "intermediate" / "teacher_outputs"
            ),
            export_dir=_resolve_path(raw_values.get("export_dir"), base_dir, workspace_dir / "exports"),
            reports_dir=_resolve_path(raw_values.get("reports_dir"), base_dir, workspace_dir / "reports"),
            logs_dir=_resolve_path(raw_values.get("logs_dir"), base_dir, workspace_dir / "logs"),
        )


@dataclass(frozen=True)
class IngestConfig:
    input_paths: tuple[Path, ...]
    recursive: bool = True
    image_extensions: tuple[str, ...] = (".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp")
    video_extensions: tuple[str, ...] = (".mp4", ".mov", ".avi", ".mkv", ".wmv", ".m4v", ".webm")

    @classmethod
    def from_dict(cls, values: dict[str, Any] | None, base_dir: Path) -> "IngestConfig":
        raw_values = _as_mapping(values, "ingest")
        input_paths = tuple(_resolve_path(item, base_dir, item) for item in raw_values.get("input_paths", []))
        return cls(
            input_paths=input_paths,
            recursive=bool(raw_values.get("recursive", True)),
            image_extensions=_normalize_suffixes(raw_values.get("image_extensions"), cls.image_extensions),
            video_extensions=_normalize_suffixes(raw_values.get("video_extensions"), cls.video_extensions),
        )

    def validate(self) -> None:
        if not self.input_paths:
            raise ValueError("ingest.input_paths must contain at least one file or directory.")


@dataclass(frozen=True)
class FrameExtractConfig:
    enabled: bool = True
    fps: float | None = None
    every_n_frames: int | None = 30
    max_frames_per_video: int | None = None
    image_extension: str = ".jpg"
    jpeg_quality: int = 95
    skip_existing: bool = True

    @classmethod
    def from_dict(cls, values: dict[str, Any] | None) -> "FrameExtractConfig":
        raw_values = _as_mapping(values, "frame_extract")
        image_extension = str(raw_values.get("image_extension", ".jpg")).lower().strip()
        if not image_extension.startswith("."):
            image_extension = f".{image_extension}"
        return cls(
            enabled=bool(raw_values.get("enabled", True)),
            fps=float(raw_values["fps"]) if raw_values.get("fps") is not None else None,
            every_n_frames=int(raw_values["every_n_frames"]) if raw_values.get("every_n_frames") is not None else None,
            max_frames_per_video=(
                int(raw_values["max_frames_per_video"]) if raw_values.get("max_frames_per_video") is not None else None
            ),
            image_extension=image_extension,
            jpeg_quality=int(raw_values.get("jpeg_quality", 95)),
            skip_existing=bool(raw_values.get("skip_existing", True)),
        )

    def validate(self) -> None:
        if self.fps is not None and self.fps <= 0:
            raise ValueError("frame_extract.fps must be greater than 0.")
        if self.every_n_frames is not None and self.every_n_frames <= 0:
            raise ValueError("frame_extract.every_n_frames must be greater than 0.")
        if self.max_frames_per_video is not None and self.max_frames_per_video <= 0:
            raise ValueError("frame_extract.max_frames_per_video must be greater than 0.")
        if not 1 <= self.jpeg_quality <= 100:
            raise ValueError("frame_extract.jpeg_quality must be in the range [1, 100].")
        if self.enabled and self.fps is None and self.every_n_frames is None:
            raise ValueError("frame_extract requires either fps or every_n_frames when enabled.")


@dataclass(frozen=True)
class TeacherConfig:
    backend: str = "sam3"
    model_name: str = "sam3"
    predictor_factory: str | None = None
    predict_method: str = "predict"
    device: str = "auto"
    source_sets: tuple[str, ...] = ("raw_images", "frames")
    init_kwargs: dict[str, Any] = field(default_factory=dict)
    predict_kwargs: dict[str, Any] = field(default_factory=dict)
    output_masks: bool = True
    output_boxes: bool = True
    skip_existing: bool = True

    @classmethod
    def from_dict(cls, values: dict[str, Any] | None, base_dir: Path) -> "TeacherConfig":
        raw_values = _as_mapping(values, "teacher")
        source_sets = tuple(str(item) for item in raw_values.get("source_sets", ("raw_images", "frames")))
        return cls(
            backend=str(raw_values.get("backend", "sam3")),
            model_name=str(
                _resolve_optional_local_file_reference(raw_values.get("model_name", "sam3"), base_dir)
            ),
            predictor_factory=str(raw_values["predictor_factory"]) if raw_values.get("predictor_factory") else None,
            predict_method=str(raw_values.get("predict_method", "predict")),
            device=str(raw_values.get("device", "auto")),
            source_sets=source_sets,
            init_kwargs=dict(_resolve_nested_local_references(raw_values.get("init_kwargs", {}), base_dir)),
            predict_kwargs=dict(_resolve_nested_local_references(raw_values.get("predict_kwargs", {}), base_dir)),
            output_masks=bool(raw_values.get("output_masks", True)),
            output_boxes=bool(raw_values.get("output_boxes", True)),
            skip_existing=bool(raw_values.get("skip_existing", True)),
        )

    def validate(self) -> None:
        allowed_sources = {"raw_images", "frames"}
        invalid_sources = set(self.source_sets) - allowed_sources
        if invalid_sources:
            raise ValueError(f"teacher.source_sets contains unsupported values: {sorted(invalid_sources)}")
        if not self.output_masks and not self.output_boxes:
            raise ValueError("teacher must enable at least one of output_masks or output_boxes.")


@dataclass(frozen=True)
class FilterConfig:
    classes: tuple[str, ...]
    class_map: dict[str, str] = field(default_factory=dict)
    default_confidence_threshold: float = 0.25
    class_confidence_thresholds: dict[str, float] = field(default_factory=dict)
    min_area_pixels: float = 25.0
    nms_iou_threshold: float | None = 0.5
    allow_empty_labels: bool = False
    min_polygon_points: int = 3
    clip_boxes: bool = True

    @classmethod
    def from_dict(cls, values: dict[str, Any] | None) -> "FilterConfig":
        raw_values = _as_mapping(values, "filters")
        classes = tuple(str(item) for item in raw_values.get("classes", []))
        return cls(
            classes=classes,
            class_map=_normalize_string_mapping(raw_values.get("class_map")),
            default_confidence_threshold=float(raw_values.get("default_confidence_threshold", 0.25)),
            class_confidence_thresholds=_normalize_float_mapping(raw_values.get("class_confidence_thresholds")),
            min_area_pixels=float(raw_values.get("min_area_pixels", 25.0)),
            nms_iou_threshold=(
                float(raw_values["nms_iou_threshold"]) if raw_values.get("nms_iou_threshold") is not None else None
            ),
            allow_empty_labels=bool(raw_values.get("allow_empty_labels", False)),
            min_polygon_points=int(raw_values.get("min_polygon_points", 3)),
            clip_boxes=bool(raw_values.get("clip_boxes", True)),
        )

    def validate(self) -> None:
        if not self.classes:
            raise ValueError("filters.classes must contain at least one output class.")
        if len(set(self.classes)) != len(self.classes):
            raise ValueError("filters.classes must not contain duplicates.")
        if not 0.0 <= self.default_confidence_threshold <= 1.0:
            raise ValueError("filters.default_confidence_threshold must be in the range [0.0, 1.0].")
        for name, value in self.class_confidence_thresholds.items():
            if not 0.0 <= value <= 1.0:
                raise ValueError(f"filters.class_confidence_thresholds[{name!r}] must be in the range [0.0, 1.0].")
        invalid_threshold_classes = sorted(set(self.class_confidence_thresholds) - set(self.classes))
        if invalid_threshold_classes:
            raise ValueError(
                "filters.class_confidence_thresholds contains classes not present in filters.classes: "
                f"{invalid_threshold_classes}"
            )
        if self.min_area_pixels < 0:
            raise ValueError("filters.min_area_pixels must be >= 0.")
        if self.nms_iou_threshold is not None and not 0.0 <= self.nms_iou_threshold <= 1.0:
            raise ValueError("filters.nms_iou_threshold must be in the range [0.0, 1.0].")
        if self.min_polygon_points < 3:
            raise ValueError("filters.min_polygon_points must be at least 3.")
        invalid_class_targets = sorted(set(self.class_map.values()) - set(self.classes))
        if invalid_class_targets:
            raise ValueError(
                "filters.class_map contains targets not present in filters.classes: "
                f"{invalid_class_targets}"
            )


@dataclass(frozen=True)
class SplitConfig:
    train: float = 0.8
    val: float = 0.1
    test: float = 0.1
    seed: int = 1337
    group_by_source: bool = True

    @classmethod
    def from_dict(cls, values: dict[str, Any] | None) -> "SplitConfig":
        raw_values = _as_mapping(values, "split")
        return cls(
            train=float(raw_values.get("train", 0.8)),
            val=float(raw_values.get("val", 0.1)),
            test=float(raw_values.get("test", 0.1)),
            seed=int(raw_values.get("seed", 1337)),
            group_by_source=bool(raw_values.get("group_by_source", True)),
        )

    def validate(self) -> None:
        total = self.train + self.val + self.test
        if abs(total - 1.0) > 1e-9:
            raise ValueError(f"split ratios must sum to 1.0, got {total:.6f}.")
        for name, value in (("train", self.train), ("val", self.val), ("test", self.test)):
            if not 0.0 <= value <= 1.0:
                raise ValueError(f"split.{name} must be in the range [0.0, 1.0].")


@dataclass(frozen=True)
class ExportConfig:
    task: str = "both"
    dataset_name: str = "midnight_teacher_dataset"
    dataset_yaml_name: str = "dataset.yaml"
    segmentation_fallback_to_bbox: bool = True
    copy_images: bool = True
    clean_task_directories: bool = True

    @classmethod
    def from_dict(cls, values: dict[str, Any] | None) -> "ExportConfig":
        raw_values = _as_mapping(values, "export")
        return cls(
            task=str(raw_values.get("task", "both")),
            dataset_name=str(raw_values.get("dataset_name", "midnight_teacher_dataset")),
            dataset_yaml_name=str(raw_values.get("dataset_yaml_name", "dataset.yaml")),
            segmentation_fallback_to_bbox=bool(raw_values.get("segmentation_fallback_to_bbox", True)),
            copy_images=bool(raw_values.get("copy_images", True)),
            clean_task_directories=bool(raw_values.get("clean_task_directories", True)),
        )

    def validate(self) -> None:
        if self.task not in {"detect", "segment", "both"}:
            raise ValueError("export.task must be one of: detect, segment, both.")
        if not self.dataset_yaml_name.endswith((".yaml", ".yml")):
            raise ValueError("export.dataset_yaml_name must end with .yaml or .yml.")
        if not self.dataset_name.strip():
            raise ValueError("export.dataset_name must not be empty.")


@dataclass(frozen=True)
class LoggingConfig:
    level: str = "INFO"
    log_to_console: bool = True
    log_file: Path | None = None

    @classmethod
    def from_dict(cls, values: dict[str, Any] | None, base_dir: Path) -> "LoggingConfig":
        raw_values = _as_mapping(values, "logging")
        log_file = None
        if raw_values.get("log_file"):
            log_file = _resolve_path(raw_values["log_file"], base_dir, raw_values["log_file"])
        return cls(
            level=str(raw_values.get("level", "INFO")).upper(),
            log_to_console=bool(raw_values.get("log_to_console", True)),
            log_file=log_file,
        )


@dataclass(frozen=True)
class PipelineConfig:
    config_path: Path
    dry_run: bool
    paths: PathsConfig
    ingest: IngestConfig
    frame_extract: FrameExtractConfig
    teacher: TeacherConfig
    filters: FilterConfig
    split: SplitConfig
    export: ExportConfig
    logging: LoggingConfig

    def validate(self) -> None:
        self.ingest.validate()
        self.frame_extract.validate()
        self.teacher.validate()
        self.filters.validate()
        self.split.validate()
        self.export.validate()

    def with_dry_run(self, dry_run: bool) -> "PipelineConfig":
        return replace(self, dry_run=dry_run)

    @property
    def class_to_id(self) -> dict[str, int]:
        return {name: index for index, name in enumerate(self.filters.classes)}

    @property
    def requested_export_tasks(self) -> tuple[str, ...]:
        if self.export.task == "both":
            return ("detect", "segment")
        return (self.export.task,)

    @property
    def ingest_manifest_path(self) -> Path:
        return self.paths.manifests_dir / "ingest_manifest.json"

    @property
    def frame_manifest_path(self) -> Path:
        return self.paths.manifests_dir / "frame_manifest.json"

    @property
    def teacher_manifest_path(self) -> Path:
        return self.paths.manifests_dir / "teacher_manifest.json"

    @property
    def export_manifest_path(self) -> Path:
        return self.paths.manifests_dir / "export_manifest.json"

    @property
    def report_json_path(self) -> Path:
        return self.paths.reports_dir / "dataset_report.json"

    @property
    def report_markdown_path(self) -> Path:
        return self.paths.reports_dir / "dataset_report.md"

    @property
    def log_file_path(self) -> Path:
        return self.logging.log_file or (self.paths.logs_dir / "dataset_pipeline.log")

    def ensure_directories(self) -> None:
        for path in (
            self.paths.workspace_dir,
            self.paths.raw_images_dir,
            self.paths.raw_videos_dir,
            self.paths.frames_dir,
            self.paths.manifests_dir,
            self.paths.teacher_outputs_dir,
            self.paths.export_dir,
            self.paths.reports_dir,
            self.paths.logs_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)

    def task_export_root(self, task: str) -> Path:
        return self.paths.export_dir / self.export.dataset_name / task


def load_config(config_path: str | Path) -> PipelineConfig:
    resolved_config_path = Path(config_path).resolve()
    with resolved_config_path.open("r", encoding="utf-8") as handle:
        raw_data = yaml.safe_load(handle) or {}
    if not isinstance(raw_data, dict):
        raise ValueError("Top-level YAML config must be a mapping/object.")

    base_dir = resolved_config_path.parent
    config = PipelineConfig(
        config_path=resolved_config_path,
        dry_run=bool(raw_data.get("dry_run", False)),
        paths=PathsConfig.from_dict(raw_data.get("paths"), base_dir),
        ingest=IngestConfig.from_dict(raw_data.get("ingest"), base_dir),
        frame_extract=FrameExtractConfig.from_dict(raw_data.get("frame_extract")),
        teacher=TeacherConfig.from_dict(raw_data.get("teacher"), base_dir),
        filters=FilterConfig.from_dict(raw_data.get("filters")),
        split=SplitConfig.from_dict(raw_data.get("split")),
        export=ExportConfig.from_dict(raw_data.get("export")),
        logging=LoggingConfig.from_dict(raw_data.get("logging"), base_dir),
    )
    config.validate()
    return config
