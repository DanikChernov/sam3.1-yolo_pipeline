from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from dataset_pipeline.config import load_config
from dataset_pipeline.ingest import ingest_sources
from tests.helpers import create_test_image, create_test_video, write_config, write_teacher_module


class IngestTests(unittest.TestCase):
    def test_ingest_deduplicates_and_copies_supported_media(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            raw_dir = root / "raw"
            raw_dir.mkdir()
            workspace_dir = root / "workspace"

            create_test_image(raw_dir / "image_a.jpg", color=(255, 255, 255))
            (raw_dir / "image_b.jpg").write_bytes((raw_dir / "image_a.jpg").read_bytes())
            create_test_video(raw_dir / "clip.mp4", frame_count=3)
            (raw_dir / "notes.txt").write_text("ignore me", encoding="utf-8")

            teacher_factory = write_teacher_module(
                root,
                "stub_ingest_teacher",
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

            manifest = ingest_sources(config)

            self.assertEqual(manifest["counts"]["images"], 1)
            self.assertEqual(manifest["counts"]["videos"], 1)
            self.assertEqual(manifest["counts"]["duplicates"], 1)
            self.assertEqual(manifest["counts"]["unsupported"], 1)
            self.assertEqual(len(list(config.paths.raw_images_dir.glob("*.jpg"))), 1)
            self.assertEqual(len(list(config.paths.raw_videos_dir.glob("*.mp4"))), 1)

            manifest_on_disk = json.loads(config.ingest_manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(len(manifest_on_disk["items"]), 3)
            self.assertEqual(len(manifest_on_disk["errors"]), 0)


if __name__ == "__main__":
    unittest.main()
