from __future__ import annotations

import logging
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

from dataset_pipeline.config import PipelineConfig
from dataset_pipeline.label_convert import bbox_area, bbox_from_polygon, clip_bbox, polygon_area
from dataset_pipeline.teacher_model import TeacherImagePrediction, TeacherInstance

LOGGER = logging.getLogger(__name__)


@dataclass
class FilteredAnnotation:
    class_name: str
    class_id: int
    confidence: float
    bbox_xyxy: tuple[float, float, float, float]
    polygon: list[tuple[float, float]] | None = None
    area: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class SampleFilterResult:
    sample_id: str
    image_path: str
    group_key: str
    width: int
    height: int
    source_type: str
    source_path: str
    accepted_annotations: list[FilteredAnnotation]
    rejected_annotations: list[dict[str, Any]]
    sample_rejected: bool
    sample_rejection_reason: str | None = None


def _bbox_iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    inter_x1 = max(ax1, bx1)
    inter_y1 = max(ay1, by1)
    inter_x2 = min(ax2, bx2)
    inter_y2 = min(ay2, by2)
    inter_area = bbox_area((inter_x1, inter_y1, inter_x2, inter_y2))
    if inter_area <= 0.0:
        return 0.0
    union = bbox_area(a) + bbox_area(b) - inter_area
    return inter_area / union if union > 0 else 0.0


def _confidence_threshold(class_name: str, config: PipelineConfig) -> float:
    return config.filters.class_confidence_thresholds.get(class_name, config.filters.default_confidence_threshold)


def _mapped_class_name(raw_class_name: str, config: PipelineConfig) -> str | None:
    mapped = config.filters.class_map.get(raw_class_name, raw_class_name)
    return mapped if mapped in config.class_to_id else None


def _clip_polygon(polygon: list[tuple[float, float]], width: int, height: int) -> list[tuple[float, float]]:
    clipped = []
    for x, y in polygon:
        clipped.append((min(max(x, 0.0), float(width)), min(max(y, 0.0), float(height))))
    return clipped


def _reject_instance(instance: TeacherInstance, reason: str) -> dict[str, Any]:
    return {
        "class_name": instance.class_name,
        "confidence": instance.confidence,
        "reason": reason,
    }


def _apply_nms(annotations: list[FilteredAnnotation], iou_threshold: float) -> tuple[list[FilteredAnnotation], list[dict[str, Any]]]:
    accepted: list[FilteredAnnotation] = []
    rejected: list[dict[str, Any]] = []

    grouped: dict[int, list[FilteredAnnotation]] = defaultdict(list)
    for annotation in annotations:
        grouped[annotation.class_id].append(annotation)

    for class_id, class_annotations in grouped.items():
        pending = sorted(class_annotations, key=lambda item: item.confidence, reverse=True)
        while pending:
            current = pending.pop(0)
            accepted.append(current)
            survivors = []
            for candidate in pending:
                if _bbox_iou(current.bbox_xyxy, candidate.bbox_xyxy) > iou_threshold:
                    rejected.append(
                        {
                            "class_name": candidate.class_name,
                            "confidence": candidate.confidence,
                            "reason": f"nms_suppressed_by_class_{class_id}",
                        }
                    )
                else:
                    survivors.append(candidate)
            pending = survivors

    accepted.sort(key=lambda item: (item.class_id, -item.confidence, item.bbox_xyxy))
    return accepted, rejected


def apply_quality_filters(prediction: TeacherImagePrediction, config: PipelineConfig) -> SampleFilterResult:
    accepted: list[FilteredAnnotation] = []
    rejected: list[dict[str, Any]] = []

    for instance in prediction.predictions:
        mapped_class_name = _mapped_class_name(instance.class_name, config)
        if mapped_class_name is None:
            rejected.append(_reject_instance(instance, "unknown_class"))
            continue

        if instance.confidence < _confidence_threshold(mapped_class_name, config):
            rejected.append(_reject_instance(instance, "below_confidence_threshold"))
            continue

        polygon = None
        if instance.polygon is not None:
            polygon = _clip_polygon(instance.polygon, prediction.width, prediction.height) if config.filters.clip_boxes else list(instance.polygon)
            if len(polygon) < config.filters.min_polygon_points:
                rejected.append(_reject_instance(instance, "invalid_polygon"))
                continue

        bbox_xyxy = instance.bbox_xyxy
        if bbox_xyxy is None and polygon is not None:
            bbox_xyxy = bbox_from_polygon(polygon)
        if bbox_xyxy is None:
            rejected.append(_reject_instance(instance, "missing_geometry"))
            continue

        bbox_xyxy = clip_bbox(bbox_xyxy, prediction.width, prediction.height) if config.filters.clip_boxes else bbox_xyxy
        area = polygon_area(polygon) if polygon is not None else bbox_area(bbox_xyxy)
        if area < config.filters.min_area_pixels:
            rejected.append(_reject_instance(instance, "below_min_area"))
            continue

        if bbox_area(bbox_xyxy) <= 0.0:
            rejected.append(_reject_instance(instance, "invalid_bbox"))
            continue

        accepted.append(
            FilteredAnnotation(
                class_name=mapped_class_name,
                class_id=config.class_to_id[mapped_class_name],
                confidence=instance.confidence,
                bbox_xyxy=bbox_xyxy,
                polygon=polygon,
                area=area,
                metadata=dict(instance.metadata),
            )
        )

    if config.filters.nms_iou_threshold is not None and accepted:
        accepted, nms_rejections = _apply_nms(accepted, config.filters.nms_iou_threshold)
        rejected.extend(nms_rejections)

    sample_rejected = len(accepted) == 0 and not config.filters.allow_empty_labels
    sample_rejection_reason = "no_annotations_after_filtering" if sample_rejected else None
    if sample_rejected:
        LOGGER.debug("Rejected sample %s after filtering.", prediction.image_id)

    return SampleFilterResult(
        sample_id=prediction.image_id,
        image_path=str(prediction.image_path),
        group_key=prediction.group_key,
        width=prediction.width,
        height=prediction.height,
        source_type=prediction.source_type,
        source_path=prediction.source_path,
        accepted_annotations=accepted,
        rejected_annotations=rejected,
        sample_rejected=sample_rejected,
        sample_rejection_reason=sample_rejection_reason,
    )


def summarize_filter_results(results: list[SampleFilterResult]) -> dict[str, Any]:
    rejection_counter = Counter()
    class_counter = Counter()
    accepted_samples = 0

    for result in results:
        if result.sample_rejected:
            rejection_counter[result.sample_rejection_reason or "sample_rejected"] += 1
        else:
            accepted_samples += 1
        rejection_counter.update(item["reason"] for item in result.rejected_annotations)
        class_counter.update(annotation.class_name for annotation in result.accepted_annotations)

    return {
        "accepted_samples": accepted_samples,
        "rejected_samples": len(results) - accepted_samples,
        "rejection_reasons": dict(rejection_counter),
        "class_distribution": dict(class_counter),
    }
