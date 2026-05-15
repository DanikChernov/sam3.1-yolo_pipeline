from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import yaml

from dataset_pipeline.export_yolo import generate_dataset_yaml_data, write_dataset_yaml


class ExportYoloTests(unittest.TestCase):
    def test_dataset_yaml_generation(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            dataset_root = Path(temp_dir) / "exports" / "detect"
            expected = generate_dataset_yaml_data(dataset_root, ("person", "vehicle"))
            yaml_path = write_dataset_yaml(dataset_root, "dataset.yaml", ("person", "vehicle"), dry_run=False)

            self.assertTrue(yaml_path.exists())
            actual = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
            self.assertEqual(actual, expected)


if __name__ == "__main__":
    unittest.main()
