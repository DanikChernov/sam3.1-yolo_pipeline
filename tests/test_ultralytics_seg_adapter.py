from __future__ import annotations

import unittest


class UltralyticsSegAdapterImportTests(unittest.TestCase):
    def test_module_imports(self) -> None:
        from my_teacher.ultralytics_seg_adapter import UltralyticsSegPredictor, create_predictor

        self.assertTrue(callable(create_predictor))
        self.assertTrue(UltralyticsSegPredictor)


if __name__ == "__main__":
    unittest.main()
