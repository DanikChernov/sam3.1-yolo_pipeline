from __future__ import annotations

import tempfile
import textwrap
import unittest
from pathlib import Path

from dataset_pipeline.config import load_config


class ConfigLoadTests(unittest.TestCase):
    def test_load_config_resolves_paths_and_validates(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            model_dir = root / "models"
            model_dir.mkdir()
            model_path = model_dir / "teacher.pt"
            model_path.write_bytes(b"weights")
            checkpoint_dir = root / "checkpoints"
            checkpoint_dir.mkdir()
            checkpoint_path = checkpoint_dir / "sam3.pt"
            checkpoint_path.write_bytes(b"checkpoint")
            config_path = root / "dataset_pipeline.yaml"
            config_path.write_text(
                textwrap.dedent(
                    """
                    dry_run: true
                    paths:
                      workspace_dir: workspace/output
                    ingest:
                      input_paths: [input_media]
                    frame_extract:
                      enabled: true
                      every_n_frames: 10
                    teacher:
                      backend: sam3
                      model_name: ./models/teacher.pt
                      source_sets: [raw_images]
                      init_kwargs:
                        checkpoint_path: ./checkpoints/sam3.pt
                    filters:
                      classes: [person, vehicle]
                      class_map:
                        car: vehicle
                      default_confidence_threshold: 0.25
                      min_area_pixels: 32
                    split:
                      train: 0.7
                      val: 0.2
                      test: 0.1
                      seed: 123
                    export:
                      task: detect
                    logging:
                      level: DEBUG
                    """
                ).strip(),
                encoding="utf-8",
            )

            config = load_config(config_path)

            self.assertTrue(config.dry_run)
            self.assertEqual(config.paths.workspace_dir, (root / "workspace" / "output").resolve())
            self.assertEqual(config.ingest.input_paths[0], (root / "input_media").resolve())
            self.assertEqual(config.teacher.model_name, str(model_path.resolve()))
            self.assertEqual(config.teacher.init_kwargs["checkpoint_path"], str(checkpoint_path.resolve()))
            self.assertEqual(config.class_to_id["person"], 0)
            self.assertEqual(config.class_to_id["vehicle"], 1)
            self.assertEqual(config.requested_export_tasks, ("detect",))


if __name__ == "__main__":
    unittest.main()
