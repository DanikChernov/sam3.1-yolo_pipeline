from __future__ import annotations

from typing import Any

from dataset_pipeline.runtime import resolve_ultralytics_device


class UltralyticsSegPredictor:
    def __init__(
        self,
        *,
        model_name: str,
        device: str = "cpu",
        conf: float = 0.25,
        iou: float = 0.45,
        imgsz: int = 640,
        max_det: int = 300,
        **_: Any,
    ) -> None:
        try:
            from ultralytics import YOLO
            import torch
        except ImportError as exc:
            raise RuntimeError(
                "Ultralytics is required for this adapter. Install it with: python -m pip install ultralytics"
            ) from exc

        self.model = YOLO(model_name)
        self.device_request = str(device)
        self.device = resolve_ultralytics_device(device, torch)
        self.conf = float(conf)
        self.iou = float(iou)
        self.imgsz = int(imgsz)
        self.max_det = int(max_det)

    def predict(self, image_path: str, **predict_kwargs: Any) -> dict[str, Any]:
        conf = float(predict_kwargs.get("conf", self.conf))
        iou = float(predict_kwargs.get("iou", self.iou))
        imgsz = int(predict_kwargs.get("imgsz", self.imgsz))
        max_det = int(predict_kwargs.get("max_det", self.max_det))

        results = self.model.predict(
            source=image_path,
            task="segment",
            device=self.device,
            conf=conf,
            iou=iou,
            imgsz=imgsz,
            max_det=max_det,
            verbose=False,
        )
        result = results[0]
        height, width = result.orig_shape

        predictions: list[dict[str, Any]] = []
        masks_xy = result.masks.xy if result.masks is not None else []

        for index, box in enumerate(result.boxes):
            class_id = int(box.cls[0].item())
            class_name = str(result.names[class_id])
            bbox = [float(value) for value in box.xyxy[0].tolist()]
            polygon = None
            if index < len(masks_xy):
                polygon = [[float(x), float(y)] for x, y in masks_xy[index].tolist()]

            predictions.append(
                {
                    "class_name": class_name,
                    "confidence": float(box.conf[0].item()),
                    "bbox": bbox,
                    "polygon": polygon,
                }
            )

        return {
            "width": int(width),
            "height": int(height),
            "predictions": predictions,
        }


def create_predictor(model_name: str, device: str, **kwargs: Any) -> UltralyticsSegPredictor:
    return UltralyticsSegPredictor(model_name=model_name, device=device, **kwargs)
