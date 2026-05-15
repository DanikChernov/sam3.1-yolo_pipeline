from __future__ import annotations

import tempfile
import textwrap
import unittest
from pathlib import Path

from dataset_pipeline.config import load_config
from dataset_pipeline.label_convert import yolo_detection_line, yolo_segmentation_line
from dataset_pipeline.quality_filter import apply_quality_filters
from dataset_pipeline.teacher_model import TeacherImagePrediction, TeacherInstance


def _build_test_config(root: Path):
    config_path = root / "config.yaml"
    config_path.write_text(
        textwrap.dedent(
            """
            dry_run: true
            ingest:
              input_paths: [input_media]
            frame_extract:
              enabled: true
              every_n_frames: 10
            teacher:
              backend: sam3
              model_name: sam3
              source_sets: [raw_images]
            filters:
              classes: [person]
              default_confidence_threshold: 0.3
              min_area_pixels: 10
              nms_iou_threshold: null
            split:
              train: 0.8
              val: 0.1
              test: 0.1
            export:
              task: both
            logging:
              level: INFO
            """
        ).strip(),
        encoding="utf-8",
    )
    return load_config(config_path)


class LabelConvertTests(unittest.TestCase):
    def test_quality_filter_and_yolo_conversion(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = _build_test_config(Path(temp_dir))
            prediction = TeacherImagePrediction(
                image_id="sample-1",
                image_path=Path("sample.jpg"),
                source_type="raw_image",
                group_key="sample-1",
                width=200,
                height=100,
                source_path="raw/sample.jpg",
                predictions=[
                    TeacherInstance(
                        class_name="person",
                        confidence=0.95,
                        bbox_xyxy=(20.0, 10.0, 60.0, 50.0),
                        polygon=[(20.0, 10.0), (60.0, 10.0), (60.0, 50.0), (20.0, 50.0)],
                    ),
                    TeacherInstance(
                        class_name="person",
                        confidence=0.1,
                        bbox_xyxy=(0.0, 0.0, 2.0, 2.0),
                    ),
                ],
            )

            result = apply_quality_filters(prediction, config)

            self.assertFalse(result.sample_rejected)
            self.assertEqual(len(result.accepted_annotations), 1)
            self.assertEqual(result.rejected_annotations[0]["reason"], "below_confidence_threshold")

            annotation = result.accepted_annotations[0]
            self.assertEqual(yolo_detection_line(annotation.class_id, annotation.bbox_xyxy, 200, 100), "0 0.200000 0.300000 0.200000 0.400000")
            self.assertEqual(
                yolo_segmentation_line(annotation.class_id, annotation.polygon or [], 200, 100),
                "0 0.100000 0.100000 0.300000 0.100000 0.300000 0.500000 0.100000 0.500000",
            )


if __name__ == "__main__":
    unittest.main()
