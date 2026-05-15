from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from dataset_pipeline.config import load_config
from dataset_pipeline.ingest import ingest_sources
from dataset_pipeline.teacher_model import run_teacher_inference
from tests.helpers import create_test_image, write_config, write_teacher_module


class TeacherInferenceTests(unittest.TestCase):
    def test_teacher_inference_records_per_image_failures_and_successes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            raw_dir = root / "raw"
            raw_dir.mkdir()
            workspace_dir = root / "workspace"

            create_test_image(raw_dir / "ok.jpg", color=(255, 255, 255))
            create_test_image(raw_dir / "fail.jpg", color=(0, 0, 255))

            teacher_factory = write_teacher_module(
                root,
                "stub_teacher_failure",
                """
                from pathlib import Path

                def create_predictor(model_name, device, **kwargs):
                    class Predictor:
                        def predict(self, image_path, **predict_kwargs):
                            path = Path(image_path)
                            if "fail" in path.name:
                                raise RuntimeError("synthetic failure")
                            return {
                                "predictions": [
                                    {
                                        "class_name": "person",
                                        "confidence": 0.9,
                                        "bbox": [10, 10, 40, 40],
                                        "polygon": [[10, 10], [40, 10], [40, 40], [10, 40]],
                                    }
                                ]
                            }
                    return Predictor()
                """,
            )

            config_path = root / "config.yaml"
            write_config(
                config_path,
                raw_input_dir=raw_dir,
                workspace_dir=workspace_dir,
                teacher_factory=teacher_factory,
                teacher_source_sets=["raw_images"],
            )
            config = load_config(config_path)

            ingest_sources(config)
            manifest = run_teacher_inference(config)

            self.assertEqual(manifest["counts"]["candidates"], 2)
            self.assertEqual(manifest["counts"]["written"], 1)
            self.assertEqual(manifest["counts"]["failed"], 1)
            statuses = {item["status"] for item in manifest["items"]}
            self.assertEqual(statuses, {"written", "error"})

            json_outputs = list(config.paths.teacher_outputs_dir.glob("*.json"))
            self.assertEqual(len(json_outputs), 1)
            payload = json.loads(json_outputs[0].read_text(encoding="utf-8"))
            self.assertEqual(payload["predictions"][0]["class_name"], "person")


if __name__ == "__main__":
    unittest.main()
