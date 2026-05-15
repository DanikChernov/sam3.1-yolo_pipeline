from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from dataset_pipeline.cli import main
from dataset_pipeline.config import load_config
from dataset_pipeline.export_yolo import export_yolo_dataset
from tests.helpers import create_test_image, create_test_video, write_config, write_teacher_module


class PipelineIntegrationTests(unittest.TestCase):
    def test_run_all_builds_detect_and_segment_datasets_and_cleans_stale_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            raw_dir = root / "raw"
            raw_dir.mkdir()
            workspace_dir = root / "workspace"

            create_test_image(raw_dir / "image.jpg", color=(255, 255, 255))
            create_test_video(raw_dir / "video.mp4", frame_count=5)

            teacher_factory = write_teacher_module(
                root,
                "stub_teacher_ok",
                """
                def create_predictor(model_name, device, **kwargs):
                    class Predictor:
                        def predict(self, image_path, **predict_kwargs):
                            return {
                                "predictions": [
                                    {
                                        "class_name": "person",
                                        "confidence": 0.95,
                                        "bbox": [10, 10, 40, 40],
                                        "polygon": [[10, 10], [40, 10], [40, 40], [10, 40]],
                                    }
                                ]
                            }
                    return Predictor()
                """,
            )

            config_path = root / "config.yaml"
            write_config(config_path, raw_input_dir=raw_dir, workspace_dir=workspace_dir, teacher_factory=teacher_factory)

            exit_code = main(["run-all", "--config", str(config_path)])
            self.assertEqual(exit_code, 0)

            config = load_config(config_path)
            detect_root = config.task_export_root("detect")
            segment_root = config.task_export_root("segment")
            self.assertTrue((detect_root / "dataset.yaml").exists())
            self.assertTrue((segment_root / "dataset.yaml").exists())
            self.assertTrue((config.report_json_path).exists())
            self.assertTrue((config.report_markdown_path).exists())

            detect_labels = list((detect_root / "labels").rglob("*.txt"))
            segment_labels = list((segment_root / "labels").rglob("*.txt"))
            self.assertGreaterEqual(len(detect_labels), 1)
            self.assertGreaterEqual(len(segment_labels), 1)

            stale_file = detect_root / "images" / "train" / "stale.jpg"
            stale_file.parent.mkdir(parents=True, exist_ok=True)
            stale_file.write_bytes(b"stale")
            self.assertTrue(stale_file.exists())

            teacher_outputs_dir = config.paths.teacher_outputs_dir
            (teacher_outputs_dir / "broken.json").write_text("{bad json", encoding="utf-8")

            summary = export_yolo_dataset(config)
            self.assertFalse(stale_file.exists())
            self.assertEqual(len(summary["teacher_output_errors"]), 1)
            self.assertEqual(sorted(summary["tasks"]), ["detect", "segment"])

            export_manifest = json.loads(config.export_manifest_path.read_text(encoding="utf-8"))
            self.assertIn("filter_summary", export_manifest)
            self.assertIn("teacher_output_errors", export_manifest)
            self.assertIn("export_errors", export_manifest)
            self.assertEqual(len(export_manifest["export_errors"]), 0)

            sample_label = detect_labels[0].read_text(encoding="utf-8").strip()
            self.assertTrue(sample_label.startswith("0 "))


if __name__ == "__main__":
    unittest.main()
