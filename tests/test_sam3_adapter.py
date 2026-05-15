from __future__ import annotations

import unittest

from my_teacher.sam3_adapter import (
    Sam3Predictor,
    _extract_prediction_records,
    _normalize_device,
    _normalize_model_name,
    _normalize_prompt_mapping,
    _validate_torch_device,
)


class Sam3AdapterTests(unittest.TestCase):
    def test_validate_torch_device(self) -> None:
        class _Cuda:
            @staticmethod
            def is_available() -> bool:
                return False

        class _Torch:
            cuda = _Cuda()

        with self.assertRaises(RuntimeError):
            _validate_torch_device(_Torch(), "cuda")

    def test_normalize_device_and_model_name(self) -> None:
        self.assertEqual(_normalize_device("cuda:0"), "cuda")
        self.assertEqual(_normalize_device("cpu"), "cpu")
        self.assertEqual(_normalize_device("auto"), "auto")
        self.assertEqual(_normalize_model_name("sam3.1"), "sam3.1")
        self.assertEqual(_normalize_model_name("facebook/sam3"), "facebook/sam3")

    def test_normalize_prompt_mapping(self) -> None:
        mapping = _normalize_prompt_mapping(
            {
                "person": "person",
                "vehicle": ["car", "truck", "vehicle"],
            }
        )
        self.assertEqual(mapping["person"], ["person"])
        self.assertEqual(mapping["vehicle"], ["car", "truck", "vehicle"])

    def test_extract_prediction_records_filters_low_scores(self) -> None:
        output = {
            "masks": [
                [[1, 1], [1, 1]],
                [[0, 0], [0, 0]],
            ],
            "boxes": [
                [1, 2, 3, 4],
                [4, 5, 6, 7],
            ],
            "scores": [0.9, 0.01],
        }

        predictions = _extract_prediction_records(
            class_name="person",
            prompt="person",
            output=output,
            min_score=0.1,
        )

        self.assertEqual(len(predictions), 1)
        self.assertEqual(predictions[0]["class_name"], "person")
        self.assertEqual(predictions[0]["bbox"], [1.0, 2.0, 3.0, 4.0])
        self.assertEqual(predictions[0]["metadata"]["prompt"], "person")

    def test_resolve_checkpoint_path_supports_default_sam3_download(self) -> None:
        checkpoint_path, load_from_hf = Sam3Predictor._resolve_checkpoint_path(
            model_name="sam3",
            hf_repo_id=None,
            checkpoint_filename=None,
            download_ckpt_from_hf=lambda: "C:/cache/sam3.pt",
            hf_hub_download=lambda **_: None,
        )
        self.assertEqual(checkpoint_path, "C:\\cache\\sam3.pt")
        self.assertFalse(load_from_hf)

    def test_resolve_checkpoint_path_requires_explicit_file_for_sam31(self) -> None:
        with self.assertRaises(RuntimeError):
            Sam3Predictor._resolve_checkpoint_path(
                model_name="sam3.1",
                hf_repo_id=None,
                checkpoint_filename=None,
                download_ckpt_from_hf=lambda: "ignored",
                hf_hub_download=lambda **_: None,
            )


if __name__ == "__main__":
    unittest.main()
