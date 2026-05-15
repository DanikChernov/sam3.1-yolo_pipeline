from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

import torch
from ultralytics import YOLO

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from dataset_pipeline.cli import main as pipeline_main
from dataset_pipeline.config import load_config
from dataset_pipeline.runtime import get_torch_runtime_summary, resolve_ultralytics_device


CONFIG_PATH = REPO_ROOT / "configs" / "validation_sam3_smoke.yaml"
SUMMARY_PATH = REPO_ROOT / "validation_workspace" / "sam3_smoke" / "validation_summary.json"


def _clean_previous_artifacts() -> None:
    config = load_config(CONFIG_PATH)
    for path in (config.paths.workspace_dir, SUMMARY_PATH.parent):
        if path.exists():
            shutil.rmtree(path)


def _run_pipeline() -> dict[str, Any]:
    exit_code = pipeline_main(["run-all", "--config", str(CONFIG_PATH)])
    if exit_code != 0:
        raise RuntimeError(f"Pipeline CLI exited with code {exit_code}")

    config = load_config(CONFIG_PATH)
    export_manifest = json.loads(config.export_manifest_path.read_text(encoding="utf-8"))
    report = json.loads(config.report_json_path.read_text(encoding="utf-8"))
    return {
        "config": config,
        "export_manifest": export_manifest,
        "report": report,
    }


def _first_parameter(model: YOLO) -> torch.Tensor:
    return next(model.model.parameters()).detach().float().cpu().clone()


def _train_yolo_segment_student(dataset_yaml: Path, output_dir: Path) -> dict[str, Any]:
    model_path = REPO_ROOT / "yolo26n-seg.pt"
    model = YOLO(str(model_path))
    initial_tensor = _first_parameter(model)
    resolved_device = resolve_ultralytics_device("auto", torch)

    train_results = model.train(
        data=str(dataset_yaml),
        epochs=1,
        imgsz=128,
        batch=2,
        workers=0,
        device=resolved_device,
        project=str(output_dir),
        name="segment_student",
        exist_ok=True,
        verbose=True,
        plots=False,
        save=True,
        cache=False,
    )

    run_dir = Path(model.trainer.save_dir)
    best_path = run_dir / "weights" / "best.pt"
    last_path = run_dir / "weights" / "last.pt"
    trained_path = best_path if best_path.exists() else last_path
    if not trained_path.exists():
        raise RuntimeError(f"No trained weights produced for the segment student: {trained_path}")

    trained_model = YOLO(str(trained_path))
    trained_tensor = _first_parameter(trained_model)
    weights_changed = not torch.allclose(initial_tensor, trained_tensor)

    results_csv = run_dir / "results.csv"
    if not results_csv.exists():
        raise RuntimeError(f"Training did not produce results.csv for segment student: {results_csv}")

    return {
        "task": "segment",
        "model_name": str(model_path),
        "dataset_yaml": str(dataset_yaml),
        "device": resolved_device,
        "run_dir": str(run_dir),
        "trained_weights": str(trained_path),
        "weights_changed": bool(weights_changed),
        "metrics": _jsonify(getattr(train_results, "results_dict", {})),
    }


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


def main() -> None:
    _clean_previous_artifacts()
    pipeline_result = _run_pipeline()

    config = pipeline_result["config"]
    export_manifest = pipeline_result["export_manifest"]
    segment_yaml = config.task_export_root("segment") / config.export.dataset_yaml_name

    training_root = config.paths.workspace_dir / "training_validation"
    segment_training = _train_yolo_segment_student(segment_yaml, training_root)

    segment_label_files = list((config.task_export_root("segment") / "labels").rglob("*.txt"))
    segment_line_example = ""
    if segment_label_files:
        segment_line_example = segment_label_files[0].read_text(encoding="utf-8").strip().splitlines()[0]

    summary = {
        "config_path": str(CONFIG_PATH),
        "workspace_dir": str(config.paths.workspace_dir),
        "torch_runtime": get_torch_runtime_summary(),
        "pipeline": {
            "export_manifest_path": str(config.export_manifest_path),
            "report_json_path": str(config.report_json_path),
            "accepted_samples": export_manifest["accepted_samples"],
            "splits": export_manifest["splits"],
            "tasks": export_manifest["tasks"],
        },
        "student_model": str(REPO_ROOT / "yolo26n-seg.pt"),
        "segmentation_export_check": {
            "label_file_count": len(segment_label_files),
            "example_label_line": segment_line_example,
            "looks_like_polygon": len(segment_line_example.split()) > 5 if segment_line_example else False,
        },
        "training": {
            "segment": segment_training,
        },
    }

    SUMMARY_PATH.parent.mkdir(parents=True, exist_ok=True)
    SUMMARY_PATH.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    print(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
