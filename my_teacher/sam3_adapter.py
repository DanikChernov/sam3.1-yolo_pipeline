from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from dataset_pipeline.runtime import resolve_sam_device

LOGGER = logging.getLogger(__name__)


def _normalize_device(device: str) -> str:
    normalized = str(device).strip().lower()
    if normalized in {"", "auto"}:
        return "auto"
    if normalized.startswith("cuda"):
        return "cuda"
    if normalized == "cpu":
        return "cpu"
    raise ValueError(
        f"Unsupported SAM3 device {device!r}. Use 'auto', 'cuda', 'cuda:0' style values, or 'cpu'."
    )


def _validate_torch_device(torch_module: Any, device: str) -> None:
    if device == "auto":
        return
    if device == "cuda" and not torch_module.cuda.is_available():
        raise RuntimeError(
            "SAM3 was configured for CUDA, but the installed PyTorch build does not have CUDA available. "
            "Install a CUDA-enabled PyTorch wheel or change teacher.device to 'cpu' or 'auto'."
        )


def _normalize_model_name(model_name: str) -> str:
    normalized = str(model_name).strip().lower()
    return normalized or "sam3"


def _resolve_bpe_path(bpe_path: str | None) -> str | None:
    if bpe_path:
        return str(Path(bpe_path).resolve())

    repo_root = Path(__file__).resolve().parent.parent
    fallback = repo_root / "checkpoints" / "bpe_simple_vocab_16e6.txt.gz"
    if fallback.exists():
        return str(fallback)
    return None


def _normalize_prompt_mapping(value: Any) -> dict[str, list[str]]:
    if not isinstance(value, dict) or not value:
        raise ValueError(
            "SAM3 adapter requires teacher.predict_kwargs.class_prompts as a non-empty mapping of "
            "output_class -> prompt string or list of prompt strings."
        )

    normalized: dict[str, list[str]] = {}
    for class_name, prompts in value.items():
        if isinstance(prompts, str):
            prompt_list = [prompts]
        elif isinstance(prompts, (list, tuple)):
            prompt_list = [str(prompt).strip() for prompt in prompts if str(prompt).strip()]
        else:
            raise ValueError(
                "Each SAM3 class prompt entry must be a string or a list of strings. "
                f"Received {type(prompts).__name__} for class {class_name!r}."
            )

        prompt_list = [prompt for prompt in prompt_list if prompt]
        if not prompt_list:
            raise ValueError(f"SAM3 class {class_name!r} has no usable prompts configured.")
        normalized[str(class_name)] = prompt_list
    return normalized


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if hasattr(value, "detach"):
        value = value.detach().cpu()
    if hasattr(value, "numpy"):
        value = value.numpy()
    if hasattr(value, "tolist"):
        value = value.tolist()
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    return [value]


def _extract_prediction_records(
    class_name: str,
    prompt: str,
    output: dict[str, Any],
    min_score: float,
) -> list[dict[str, Any]]:
    masks = _as_list(output.get("masks"))
    boxes = _as_list(output.get("boxes"))
    scores = _as_list(output.get("scores"))
    count = min(len(masks), len(boxes), len(scores))

    predictions: list[dict[str, Any]] = []
    for index in range(count):
        score = float(scores[index])
        if score < min_score:
            continue

        box = boxes[index]
        if hasattr(box, "tolist"):
            box = box.tolist()

        mask = masks[index]
        if hasattr(mask, "detach"):
            mask = mask.detach().cpu()
        if hasattr(mask, "numpy"):
            mask = mask.numpy()

        predictions.append(
            {
                "class_name": class_name,
                "confidence": score,
                "bbox": [float(value) for value in box],
                "mask": mask,
                "metadata": {
                    "prompt": prompt,
                    "prompt_instance_index": index,
                },
            }
        )
    return predictions


class Sam3Predictor:
    def __init__(
        self,
        *,
        model_name: str,
        device: str,
        checkpoint_path: str | None = None,
        load_from_hf: bool = True,
        hf_repo_id: str | None = None,
        checkpoint_filename: str | None = None,
        enable_segmentation: bool = True,
        enable_inst_interactivity: bool = False,
        compile: bool = False,
        bpe_path: str | None = None,
        resolution: int = 1008,
        processor_confidence_threshold: float | None = None,
        default_min_score: float = 0.0,
        class_prompts: dict[str, str | list[str]] | None = None,
        **_: Any,
    ) -> None:
        try:
            from huggingface_hub import hf_hub_download
            from sam3 import model_builder as sam3_model_builder
            from sam3.model.decoder import TransformerDecoder
            from sam3.model.position_encoding import PositionEmbeddingSine
            from sam3.model_builder import build_sam3_image_model, download_ckpt_from_hf
            from sam3.model.sam3_image_processor import Sam3Processor
            import torch
        except ImportError as exc:
            raise RuntimeError(
                "The official Meta SAM3 package is not installed. Install it first, for example:\n"
                "python -m pip install sam3==0.1.3"
            ) from exc

        self._torch = torch
        self._default_min_score = float(default_min_score)
        self._prompt_mapping = _normalize_prompt_mapping(class_prompts) if class_prompts else None
        self._model_name = _normalize_model_name(model_name)
        _validate_torch_device(torch, _normalize_device(device))
        builder_device = resolve_sam_device(device, torch)
        processor_threshold = (
            float(processor_confidence_threshold)
            if processor_confidence_threshold is not None
            else max(0.0, self._default_min_score)
        )
        processor_resolution = int(resolution)
        if processor_resolution <= 0:
            raise ValueError("SAM3 init_kwargs.resolution must be greater than 0.")

        resolved_checkpoint_path = checkpoint_path
        resolved_bpe_path = _resolve_bpe_path(bpe_path)
        load_from_hf_flag = bool(load_from_hf)
        try:
            if resolved_checkpoint_path is None and load_from_hf_flag:
                resolved_checkpoint_path, load_from_hf_flag = self._resolve_checkpoint_path(
                    model_name=self._model_name,
                    hf_repo_id=hf_repo_id,
                    checkpoint_filename=checkpoint_filename,
                    download_ckpt_from_hf=download_ckpt_from_hf,
                    hf_hub_download=hf_hub_download,
                )

            if builder_device == "cpu":
                original_create_position_encoding = sam3_model_builder._create_position_encoding
                original_get_coords = TransformerDecoder._get_coords

                def _cpu_safe_create_position_encoding(precompute_resolution: int | None = None) -> Any:
                    # sam3==0.1.3 eagerly precomputes these tensors on CUDA even for CPU builds.
                    # On CPU we skip the eager cache fill and let the module compute lazily.
                    return PositionEmbeddingSine(
                        num_pos_feats=256,
                        normalize=True,
                        scale=None,
                        temperature=10000,
                        precompute_resolution=None,
                    )

                def _cpu_safe_get_coords(H: int, W: int, device: Any) -> tuple[Any, Any]:
                    if str(device).startswith("cuda") and not torch.cuda.is_available():
                        device = "cpu"
                    return original_get_coords(H, W, device)

                sam3_model_builder._create_position_encoding = _cpu_safe_create_position_encoding
                TransformerDecoder._get_coords = staticmethod(_cpu_safe_get_coords)
                try:
                    model = build_sam3_image_model(
                        bpe_path=resolved_bpe_path,
                        device=builder_device,
                        eval_mode=True,
                        checkpoint_path=resolved_checkpoint_path,
                        load_from_HF=load_from_hf_flag,
                        enable_segmentation=enable_segmentation,
                        enable_inst_interactivity=enable_inst_interactivity,
                        compile=compile,
                    )
                finally:
                    sam3_model_builder._create_position_encoding = original_create_position_encoding
                    TransformerDecoder._get_coords = staticmethod(original_get_coords)
            else:
                model = build_sam3_image_model(
                    bpe_path=resolved_bpe_path,
                    device=builder_device,
                    eval_mode=True,
                    checkpoint_path=resolved_checkpoint_path,
                    load_from_HF=load_from_hf_flag,
                    enable_segmentation=enable_segmentation,
                    enable_inst_interactivity=enable_inst_interactivity,
                    compile=compile,
                )
        except Exception as exc:
            self._raise_model_setup_error(exc)
        self.processor = Sam3Processor(
            model,
            resolution=processor_resolution,
            device=builder_device,
            confidence_threshold=processor_threshold,
        )

    def predict(self, image_path: str, **predict_kwargs: Any) -> dict[str, Any]:
        prompt_mapping = _normalize_prompt_mapping(
            predict_kwargs.get("class_prompts", self._prompt_mapping)
        )
        min_score = float(predict_kwargs.get("min_score", self._default_min_score))

        try:
            from PIL import Image
        except ImportError as exc:
            raise RuntimeError("Pillow is required by the official SAM3 image processor.") from exc

        image = Image.open(image_path).convert("RGB")
        original_pin_memory = self._torch.Tensor.pin_memory

        def _cpu_safe_pin_memory(tensor: Any, *args: Any, **kwargs: Any) -> Any:
            if not self._torch.cuda.is_available():
                return tensor
            return original_pin_memory(tensor, *args, **kwargs)

        if not self._torch.cuda.is_available():
            self._torch.Tensor.pin_memory = _cpu_safe_pin_memory

        try:
            state = self.processor.set_image(image)

            predictions: list[dict[str, Any]] = []
            with self._torch.inference_mode():
                for class_name, prompts in prompt_mapping.items():
                    for prompt in prompts:
                        output = self.processor.set_text_prompt(prompt, state)
                        predictions.extend(
                            _extract_prediction_records(
                                class_name=class_name,
                                prompt=prompt,
                                output=output,
                                min_score=min_score,
                            )
                        )
        finally:
            self._torch.Tensor.pin_memory = original_pin_memory

        return {
            "width": image.width,
            "height": image.height,
            "predictions": predictions,
        }

    @staticmethod
    def _resolve_checkpoint_path(
        *,
        model_name: str,
        hf_repo_id: str | None,
        checkpoint_filename: str | None,
        download_ckpt_from_hf: Any,
        hf_hub_download: Any,
    ) -> tuple[str | None, bool]:
        normalized_repo_id = str(hf_repo_id).strip() if hf_repo_id else None
        normalized_checkpoint_filename = str(checkpoint_filename).strip() if checkpoint_filename else None

        if normalized_repo_id and normalized_checkpoint_filename:
            checkpoint_path = hf_hub_download(
                repo_id=normalized_repo_id,
                filename=normalized_checkpoint_filename,
                repo_type="model",
            )
            return str(Path(checkpoint_path).resolve()), False

        if model_name in {"sam3", "facebook/sam3"}:
            checkpoint_path = download_ckpt_from_hf()
            return str(Path(checkpoint_path).resolve()), False

        if model_name in {"sam3.1", "facebook/sam3.1"}:
            raise RuntimeError(
                "The installed official sam3 package can auto-download only the default facebook/sam3 checkpoint. "
                "To use SAM 3.1, set teacher.init_kwargs.hf_repo_id=facebook/sam3.1 and "
                "teacher.init_kwargs.checkpoint_filename=sam3.1_multiplex.pt, or provide "
                "teacher.init_kwargs.checkpoint_path to a local checkpoint."
            )

        raise RuntimeError(
            "SAM3 teacher.load_from_hf=true requires one of: "
            "model_name=sam3, teacher.init_kwargs.hf_repo_id + checkpoint_filename, or a local checkpoint_path."
        )

    @staticmethod
    def _raise_model_setup_error(exc: Exception) -> None:
        error_text = str(exc)
        if exc.__class__.__name__ == "GatedRepoError" or "Cannot access gated repo" in error_text:
            raise RuntimeError(
                "The official SAM3 checkpoint repo is gated for this Hugging Face account. "
                "Authenticate with `hf auth login`, request access to the target repo, or configure "
                "teacher.init_kwargs.checkpoint_path to a local checkpoint and set "
                "teacher.init_kwargs.load_from_hf=false."
            ) from exc
        raise


def create_predictor(model_name: str, device: str, **kwargs: Any) -> Sam3Predictor:
    return Sam3Predictor(model_name=model_name, device=device, **kwargs)
