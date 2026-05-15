from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from dataset_pipeline.config import load_config
from dataset_pipeline.frame_extract import extract_frames
from dataset_pipeline.ingest import ingest_sources
from tests.helpers import create_test_video, write_config, write_teacher_module


class FrameExtractTests(unittest.TestCase):
    def test_extract_frames_uses_interval_and_writes_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            raw_dir = root / "raw"
            raw_dir.mkdir()
            workspace_dir = root / "workspace"

            create_test_video(raw_dir / "clip.mp4", frame_count=5)
            teacher_factory = write_teacher_module(
                root,
                "stub_frame_teacher",
                """
                def create_predictor(model_name, device, **kwargs):
                    class Predictor:
                        def predict(self, image_path, **predict_kwargs):
                            return {"predictions": []}
                    return Predictor()
                """,
            )
            config_path = root / "config.yaml"
            write_config(config_path, raw_input_dir=raw_dir, workspace_dir=workspace_dir, teacher_factory=teacher_factory)
            config = load_config(config_path)

            ingest_sources(config)
            manifest = extract_frames(config)

            self.assertEqual(manifest["counts"]["videos"], 1)
            self.assertEqual(manifest["counts"]["frames"], 3)
            self.assertEqual(len(list(config.paths.frames_dir.rglob("*.jpg"))), 3)

            manifest_on_disk = json.loads(config.frame_manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(len(manifest_on_disk["items"]), 3)
            self.assertEqual(len(manifest_on_disk["errors"]), 0)


if __name__ == "__main__":
    unittest.main()
