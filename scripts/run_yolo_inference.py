from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from dataset_pipeline.runtime import get_torch_runtime_summary, resolve_ultralytics_device


MEDIA_SUFFIXES = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp", ".mp4", ".mov", ".avi", ".mkv", ".wmv", ".m4v", ".webm"}


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_status(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


def _display_model_path(raw_value: str) -> str:
    path = Path(raw_value)
    if path.exists():
        return str(path.resolve())
    return raw_value


def _jsonify(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _jsonify(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonify(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if hasattr(value, "item"):
        try:
            return value.item()
        except Exception:
            pass
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run YOLO inference and emit lightweight status metadata.")
    parser.add_argument("--task", choices=("detect", "segment"), required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--conf", type=float, default=0.25)
    parser.add_argument("--iou", type=float, default=0.45)
    parser.add_argument("--max-det", type=int, default=300)
    parser.add_argument("--device", default="auto")
    parser.add_argument("--project", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--status-path", required=True)
    return parser


def _collect_output_files(run_dir: Path) -> list[str]:
    if not run_dir.exists():
        return []
    files = [path for path in run_dir.rglob("*") if path.is_file() and path.suffix.lower() in MEDIA_SUFFIXES]
    files.sort()
    return [str(path) for path in files]


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    status_path = Path(args.status_path).resolve()
    project_path = Path(args.project).resolve()
    run_dir = project_path / args.name
    runtime_summary = get_torch_runtime_summary()

    base_status = {
        "state": "starting",
        "started_at": _iso_now(),
        "ended_at": None,
        "task": args.task,
        "source_path": str(Path(args.source).resolve()),
        "model_path": _display_model_path(args.model),
        "imgsz": args.imgsz,
        "conf": args.conf,
        "iou": args.iou,
        "max_det": args.max_det,
        "device_request": args.device,
        "device": None,
        "project": str(project_path),
        "run_name": args.name,
        "run_dir": str(run_dir),
        "torch_runtime": runtime_summary,
        "error": None,
    }
    _write_status(status_path, base_status)

    try:
        from ultralytics import YOLO
    except ImportError as exc:
        base_status["state"] = "failed"
        base_status["ended_at"] = _iso_now()
        base_status["error"] = "Ultralytics is not installed in this environment."
        _write_status(status_path, base_status)
        raise RuntimeError(base_status["error"]) from exc

    try:
        import torch

        resolved_device = resolve_ultralytics_device(args.device, torch)
        base_status["device"] = resolved_device
        model = YOLO(args.model)
        base_status["state"] = "running"
        _write_status(status_path, base_status)

        results = model.predict(
            source=args.source,
            task=args.task,
            imgsz=args.imgsz,
            conf=args.conf,
            iou=args.iou,
            max_det=args.max_det,
            device=resolved_device,
            project=str(project_path),
            name=args.name,
            exist_ok=True,
            save=True,
            verbose=True,
            stream=False,
            save_txt=False,
            save_conf=False,
        )

        class_counter: Counter[str] = Counter()
        prediction_count = 0
        for result in results:
            boxes = result.boxes if result.boxes is not None else []
            prediction_count += len(boxes)
            for box in boxes:
                class_id = int(box.cls[0].item())
                class_counter[str(result.names[class_id])] += 1

        base_status["state"] = "completed"
        base_status["ended_at"] = _iso_now()
        base_status["prediction_count"] = prediction_count
        base_status["class_distribution"] = dict(class_counter)
        base_status["image_count"] = len(results)
        base_status["output_files"] = _collect_output_files(run_dir)
        base_status["first_output"] = base_status["output_files"][0] if base_status["output_files"] else None
        base_status["results"] = _jsonify(
            [
                {
                    "path": getattr(result, "path", None),
                    "boxes": len(result.boxes) if result.boxes is not None else 0,
                    "orig_shape": getattr(result, "orig_shape", None),
                }
                for result in results
            ]
        )
        _write_status(status_path, base_status)
        return 0
    except Exception as exc:
        base_status["state"] = "failed"
        base_status["ended_at"] = _iso_now()
        base_status["error"] = str(exc)
        _write_status(status_path, base_status)
        raise


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
