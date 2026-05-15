from __future__ import annotations

from typing import Iterable


def polygon_area(points: Iterable[tuple[float, float]]) -> float:
    vertices = list(points)
    if len(vertices) < 3:
        return 0.0
    area = 0.0
    for index, (x1, y1) in enumerate(vertices):
        x2, y2 = vertices[(index + 1) % len(vertices)]
        area += (x1 * y2) - (x2 * y1)
    return abs(area) / 2.0


def bbox_area(bbox_xyxy: tuple[float, float, float, float]) -> float:
    x1, y1, x2, y2 = bbox_xyxy
    return max(0.0, x2 - x1) * max(0.0, y2 - y1)


def bbox_from_polygon(polygon: list[tuple[float, float]]) -> tuple[float, float, float, float]:
    xs = [point[0] for point in polygon]
    ys = [point[1] for point in polygon]
    return min(xs), min(ys), max(xs), max(ys)


def clip_bbox(
    bbox_xyxy: tuple[float, float, float, float], width: int, height: int
) -> tuple[float, float, float, float]:
    x1, y1, x2, y2 = bbox_xyxy
    return (
        min(max(x1, 0.0), float(width)),
        min(max(y1, 0.0), float(height)),
        min(max(x2, 0.0), float(width)),
        min(max(y2, 0.0), float(height)),
    )


def normalize_bbox_yolo(
    bbox_xyxy: tuple[float, float, float, float], width: int, height: int
) -> tuple[float, float, float, float]:
    x1, y1, x2, y2 = bbox_xyxy
    box_width = x2 - x1
    box_height = y2 - y1
    x_center = x1 + (box_width / 2.0)
    y_center = y1 + (box_height / 2.0)
    return (
        x_center / width,
        y_center / height,
        box_width / width,
        box_height / height,
    )


def normalize_polygon_yolo(polygon: list[tuple[float, float]], width: int, height: int) -> list[float]:
    normalized: list[float] = []
    for x, y in polygon:
        normalized.extend((x / width, y / height))
    return normalized


def bbox_to_polygon(bbox_xyxy: tuple[float, float, float, float]) -> list[tuple[float, float]]:
    x1, y1, x2, y2 = bbox_xyxy
    return [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]


def yolo_detection_line(class_id: int, bbox_xyxy: tuple[float, float, float, float], width: int, height: int) -> str:
    values = normalize_bbox_yolo(bbox_xyxy, width, height)
    return f"{class_id} " + " ".join(f"{value:.6f}" for value in values)


def yolo_segmentation_line(class_id: int, polygon: list[tuple[float, float]], width: int, height: int) -> str:
    normalized = normalize_polygon_yolo(polygon, width, height)
    return f"{class_id} " + " ".join(f"{value:.6f}" for value in normalized)
