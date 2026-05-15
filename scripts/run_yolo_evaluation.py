from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from dataset_pipeline.runtime import get_torch_runtime_summary, resolve_ultralytics_device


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
    parser = argparse.ArgumentParser(description="Run YOLO evaluation and emit lightweight status metadata.")
    parser.add_argument("--task", choices=("detect", "segment"), required=True)
    parser.add_argument("--data", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--batch", type=int, default=16)
    parser.add_argument("--split", choices=("val", "test"), default="val")
    parser.add_argument("--device", default="auto")
    parser.add_argument("--project", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--status-path", required=True)
    return parser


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
        "data_yaml": str(Path(args.data).resolve()),
        "model_path": _display_model_path(args.model),
        "imgsz": args.imgsz,
        "batch": args.batch,
        "split": args.split,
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

        results = model.val(
            data=args.data,
            split=args.split,
            imgsz=args.imgsz,
            batch=args.batch,
            device=resolved_device,
            project=str(project_path),
            name=args.name,
            exist_ok=True,
            verbose=True,
            plots=False,
            save_json=False,
        )

        base_status["state"] = "completed"
        base_status["ended_at"] = _iso_now()
        base_status["metrics"] = _jsonify(getattr(results, "results_dict", {}))
        base_status["save_dir"] = str(getattr(results, "save_dir", run_dir))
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
