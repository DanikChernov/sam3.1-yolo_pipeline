from __future__ import annotations

from typing import Any


def _normalize_request(device: str | None) -> str:
    value = "auto" if device is None else str(device).strip().lower()
    return value or "auto"


def _torch_cuda_available(torch_module: Any) -> bool:
    cuda_module = getattr(torch_module, "cuda", None)
    return bool(cuda_module and cuda_module.is_available())


def _torch_cuda_device_count(torch_module: Any) -> int:
    cuda_module = getattr(torch_module, "cuda", None)
    if cuda_module is None or not cuda_module.is_available():
        return 0
    return int(cuda_module.device_count())


def _parse_cuda_index(requested: str) -> int | None:
    if requested == "cuda":
        return 0
    if requested.startswith("cuda:"):
        raw_index = requested.partition(":")[2].strip()
        if not raw_index.isdigit():
            raise ValueError(f"Unsupported CUDA device value {requested!r}. Use 'cuda' or 'cuda:N'.")
        return int(raw_index)
    if requested.isdigit():
        return int(requested)
    return None


def _validate_cuda_index(torch_module: Any, index: int) -> None:
    device_count = _torch_cuda_device_count(torch_module)
    if device_count == 0:
        raise RuntimeError(
            "CUDA was requested, but the installed PyTorch runtime does not have CUDA available. "
            "Install a CUDA-enabled PyTorch wheel or switch the device to 'cpu'."
        )
    if index < 0 or index >= device_count:
        raise RuntimeError(
            f"CUDA device index {index} is out of range for this runtime. "
            f"Available CUDA devices: 0..{max(0, device_count - 1)}."
        )


def resolve_sam_device(device: str | None, torch_module: Any) -> str:
    requested = _normalize_request(device)
    if requested == "auto":
        return "cuda" if _torch_cuda_available(torch_module) else "cpu"
    if requested == "cpu":
        return "cpu"

    cuda_index = _parse_cuda_index(requested)
    if cuda_index is None:
        raise ValueError(
            f"Unsupported SAM3 device {device!r}. Use 'auto', 'cpu', 'cuda', or 'cuda:N'."
        )
    _validate_cuda_index(torch_module, cuda_index)
    return "cuda"


def resolve_ultralytics_device(device: str | None, torch_module: Any) -> str:
    requested = _normalize_request(device)
    if requested == "auto":
        return "0" if _torch_cuda_available(torch_module) else "cpu"
    if requested == "cpu":
        return "cpu"

    cuda_index = _parse_cuda_index(requested)
    if cuda_index is None:
        raise ValueError(
            f"Unsupported training device {device!r}. Use 'auto', 'cpu', 'cuda', 'cuda:N', or a GPU index."
        )
    _validate_cuda_index(torch_module, cuda_index)
    return str(cuda_index)


def get_torch_runtime_summary() -> dict[str, Any]:
    try:
        import torch
    except ImportError:
        return {
            "installed": False,
            "version": None,
            "cuda_available": False,
            "cuda_version": None,
            "cuda_device_count": 0,
            "cuda_devices": [],
            "recommended_teacher_device": "cpu",
            "recommended_training_device": "cpu",
            "default_request": "auto",
        }

    cuda_available = _torch_cuda_available(torch)
    cuda_devices: list[str] = []
    if cuda_available:
        for index in range(_torch_cuda_device_count(torch)):
            cuda_devices.append(str(torch.cuda.get_device_name(index)))

    return {
        "installed": True,
        "version": getattr(torch, "__version__", None),
        "cuda_available": cuda_available,
        "cuda_version": getattr(getattr(torch, "version", None), "cuda", None),
        "cuda_device_count": len(cuda_devices),
        "cuda_devices": cuda_devices,
        "recommended_teacher_device": "cuda:0" if cuda_available else "cpu",
        "recommended_training_device": "0" if cuda_available else "cpu",
        "default_request": "auto",
    }
