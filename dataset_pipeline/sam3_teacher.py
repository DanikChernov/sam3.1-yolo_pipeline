from __future__ import annotations

import importlib
import logging
from pathlib import Path
from typing import Any

from dataset_pipeline.config import TeacherConfig
from dataset_pipeline.teacher_model import TeacherImagePrediction, TeacherInstance, TeacherModel

LOGGER = logging.getLogger(__name__)


def _read_image_size(image_path: Path) -> tuple[int, int]:
    try:
        import cv2
    except ImportError as exc:
        raise RuntimeError("OpenCV is required to inspect teacher input image sizes.") from exc

    image = cv2.imread(str(image_path))
    if image is None:
        raise RuntimeError(f"Unable to read image for teacher inference: {image_path}")
    height, width = image.shape[:2]
    return int(width), int(height)


def _load_object(import_path: str) -> Any:
    module_name, _, object_name = import_path.partition(":")
    if not module_name or not object_name:
        raise ValueError(f"Invalid import path: {import_path!r}. Expected format module.submodule:object_name")
    module = importlib.import_module(module_name)
    return getattr(module, object_name)


def _polygon_from_mask(mask: Any) -> list[tuple[float, float]] | None:
    if mask is None:
        return None
    try:
        import cv2
        import numpy as np
    except ImportError as exc:
        raise RuntimeError("OpenCV and NumPy are required to convert teacher masks into polygons.") from exc

    array = np.asarray(mask).astype("uint8")
    if array.ndim > 2:
        array = array.squeeze()
    if array.ndim != 2:
        return None
    contours, _ = cv2.findContours(array, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    contour = max(contours, key=cv2.contourArea)
    points = [(float(point[0][0]), float(point[0][1])) for point in contour]
    return points if len(points) >= 3 else None


def _normalize_bbox(raw_bbox: Any) -> tuple[float, float, float, float] | None:
    if raw_bbox is None:
        return None
    if isinstance(raw_bbox, dict):
        if {"x1", "y1", "x2", "y2"} <= set(raw_bbox):
            return tuple(float(raw_bbox[key]) for key in ("x1", "y1", "x2", "y2"))
        if {"x", "y", "width", "height"} <= set(raw_bbox):
            x1 = float(raw_bbox["x"])
            y1 = float(raw_bbox["y"])
            x2 = x1 + float(raw_bbox["width"])
            y2 = y1 + float(raw_bbox["height"])
            return x1, y1, x2, y2
    if isinstance(raw_bbox, (list, tuple)) and len(raw_bbox) == 4:
        return tuple(float(value) for value in raw_bbox)
    return None


def _normalize_polygon(raw_polygon: Any) -> list[tuple[float, float]] | None:
    if raw_polygon is None:
        return None
    points: list[tuple[float, float]] = []
    for point in raw_polygon:
        if isinstance(point, dict):
            points.append((float(point["x"]), float(point["y"])))
        else:
            x, y = point
            points.append((float(x), float(y)))
    return points if len(points) >= 3 else None


class Sam3TeacherModel(TeacherModel):
    """Adapter for a SAM3-style teacher predictor.

    The configured factory must return either a callable or an object with a callable
    method named by ``predict_method``. That callable is expected to return either:
    1. ``{"width": int, "height": int, "predictions": [...]}``, or
    2. a list of prediction dictionaries.

    Each prediction dictionary may contain:
    - ``class_name`` or ``label`` or ``class``
    - ``confidence`` or ``score``
    - ``bbox`` or ``box`` as ``[x1, y1, x2, y2]`` or a dict with corners
    - ``polygon`` or ``segmentation`` as a list of points
    - ``mask`` as a 2D binary mask, which will be converted to the largest polygon
    """

    def __init__(self, config: TeacherConfig) -> None:
        super().__init__(config)
        if not config.predictor_factory:
            raise ValueError(
                "teacher.predictor_factory is required for the SAM3 adapter. "
                "Point it at a factory such as your_package.sam3_adapter:create_predictor"
            )
        factory = _load_object(config.predictor_factory)
        self.predictor = factory(model_name=config.model_name, device=config.device, **config.init_kwargs)

    def _invoke_predictor(self, image_path: Path) -> Any:
        payload = {"image_path": str(image_path), **self.config.predict_kwargs}
        target = self.predictor
        if hasattr(target, self.config.predict_method):
            method = getattr(target, self.config.predict_method)
            try:
                return method(**payload)
            except TypeError:
                return method(str(image_path), **self.config.predict_kwargs)
        if callable(target):
            try:
                return target(**payload)
            except TypeError:
                return target(str(image_path), **self.config.predict_kwargs)
        raise TypeError("Configured teacher predictor is not callable.")

    def predict(self, image_record: dict[str, Any]) -> TeacherImagePrediction:
        image_path = Path(image_record["image_path"])
        raw_output = self._invoke_predictor(image_path)

        width: int
        height: int
        raw_predictions: list[dict[str, Any]]
        if isinstance(raw_output, dict):
            width = int(raw_output.get("width", 0))
            height = int(raw_output.get("height", 0))
            raw_predictions = list(raw_output.get("predictions", []))
        elif isinstance(raw_output, list):
            width = 0
            height = 0
            raw_predictions = raw_output
        else:
            raise TypeError("Teacher predictor returned unsupported output type. Expected dict or list.")

        if width <= 0 or height <= 0:
            width, height = _read_image_size(image_path)

        predictions: list[TeacherInstance] = []
        for item in raw_predictions:
            class_name = item.get("class_name") or item.get("label") or item.get("class")
            if not class_name:
                LOGGER.debug("Skipping prediction without class label for image %s", image_path)
                continue
            polygon = _normalize_polygon(item.get("polygon") or item.get("segmentation"))
            if polygon is None and self.config.output_masks:
                polygon = _polygon_from_mask(item.get("mask"))
            bbox = _normalize_bbox(item.get("bbox") or item.get("box"))
            predictions.append(
                TeacherInstance(
                    class_name=str(class_name),
                    confidence=float(item.get("confidence", item.get("score", 0.0))),
                    bbox_xyxy=bbox if self.config.output_boxes else None,
                    polygon=polygon if self.config.output_masks else None,
                    metadata={key: value for key, value in item.items() if key not in {"class_name", "label", "class", "confidence", "score", "bbox", "box", "polygon", "segmentation", "mask"}},
                )
            )

        return TeacherImagePrediction(
            image_id=str(image_record["image_id"]),
            image_path=image_path,
            source_type=str(image_record["source_type"]),
            group_key=str(image_record["group_key"]),
            width=width,
            height=height,
            source_path=str(image_record["source_path"]),
            predictions=predictions,
            metadata=dict(image_record.get("metadata", {})),
        )
