from __future__ import annotations

import unittest

from dataset_pipeline.runtime import resolve_sam_device, resolve_ultralytics_device


class _CudaAvailable:
    @staticmethod
    def is_available() -> bool:
        return True

    @staticmethod
    def device_count() -> int:
        return 2

    @staticmethod
    def get_device_name(index: int) -> str:
        return f"GPU {index}"


class _CudaUnavailable:
    @staticmethod
    def is_available() -> bool:
        return False


class _TorchWithCuda:
    cuda = _CudaAvailable()


class _TorchWithoutCuda:
    cuda = _CudaUnavailable()


class RuntimeTests(unittest.TestCase):
    def test_resolve_sam_device(self) -> None:
        self.assertEqual(resolve_sam_device("auto", _TorchWithCuda()), "cuda")
        self.assertEqual(resolve_sam_device("auto", _TorchWithoutCuda()), "cpu")
        self.assertEqual(resolve_sam_device("cuda:1", _TorchWithCuda()), "cuda")

    def test_resolve_ultralytics_device(self) -> None:
        self.assertEqual(resolve_ultralytics_device("auto", _TorchWithCuda()), "0")
        self.assertEqual(resolve_ultralytics_device("auto", _TorchWithoutCuda()), "cpu")
        self.assertEqual(resolve_ultralytics_device("cuda:1", _TorchWithCuda()), "1")
        self.assertEqual(resolve_ultralytics_device("1", _TorchWithCuda()), "1")

    def test_resolve_cuda_without_runtime_raises(self) -> None:
        with self.assertRaises(RuntimeError):
            resolve_ultralytics_device("cuda", _TorchWithoutCuda())


if __name__ == "__main__":
    unittest.main()
