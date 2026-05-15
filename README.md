# Midnight AI Dataset Pipeline

This repo is a file-based dataset generation pipeline for SAM 3.1-to-YOLO workflows. It ingests raw images and videos, extracts frames, runs a real SAM teacher, stores inspectable intermediate JSON, and exports Ultralytics-ready detection and segmentation datasets for YOLO26 fine-tuning.

## Core capabilities

- raw image and video ingest with SHA-1 deduplication
- configurable OpenCV frame extraction
- real SAM3 teacher inference through [my_teacher/sam3_adapter.py](/C:/Users/admin/PycharmProjects/PythonProject4/my_teacher/sam3_adapter.py)
- intermediate teacher outputs written as JSON for inspection and debugging
- class mapping, per-class confidence thresholds, minimum-area rejection, and optional NMS
- deterministic train/val/test splitting with source grouping
- YOLO detection and segmentation export
- `dataset.yaml` generation
- JSON and Markdown reports

## Project layout

```text
dataset_pipeline/
  cli.py
  config.py
  export_yolo.py
  frame_extract.py
  ingest.py
  label_convert.py
  quality_filter.py
  report.py
  runtime.py
  sam3_teacher.py
  split_dataset.py
  teacher_model.py
my_teacher/
  sam3_adapter.py
configs/
  dataset_pipeline.yaml
  validation_sam3_smoke.yaml
validation_data/
  ultralytics_smoke/raw/
scripts/
  run_sam3_smoke_validation.py
  run_yolo_training.py
  run_yolo_inference.py
  run_yolo_evaluation.py
tests/
```

## Install

Base pipeline:

```powershell
python -m pip install -r requirements.txt
```

YOLO training and evaluation:

```powershell
python -m pip install -r requirements-yolo.txt
```

SAM 3.1 runtime:

```powershell
python -m pip install -r requirements-sam3-windows.txt
```

On Windows, both requirement bundles now pull the tested CUDA PyTorch wheels from [requirements-torch-windows.txt](/C:/Users/DanikVelikiy/PycharmProjects/PythonProject4/requirements-torch-windows.txt:1):

- `torch==2.12.0+cu126`
- `torchvision==0.27.0+cu126`

The SAM runtime requirements use `sam3==0.1.3`. The repo also ships a local `sam3.1_multiplex.pt` checkpoint at the repo root, and the default configs now point at that local file.

## CUDA setup

The code resolves `device: auto` to CUDA when the installed PyTorch runtime exposes it.

Fallback behavior:

- NVIDIA + CUDA runtime available: use `cuda:0` for the teacher and GPU `0` for Ultralytics.
- No CUDA runtime or no NVIDIA GPU: fall back to CPU automatically.

The fallback is CPU, not AMD/Intel GPU acceleration. This repo does not currently ship a DirectML or ROCm path for Windows.

## Checkpoints

The default configs use the local `sam3.1_multiplex.pt` checkpoint:

- `teacher.model_name: sam3.1`
- `teacher.init_kwargs.load_from_hf: false`
- `teacher.init_kwargs.checkpoint_path: ../sam3.1_multiplex.pt`
- `teacher.init_kwargs.bpe_path: ../checkpoints/bpe_simple_vocab_16e6.txt.gz`

If you want to switch back to Hugging Face checkpoint loading, set `load_from_hf: true` and provide the corresponding repo configuration instead of a local checkpoint path.

## Main config

Edit [configs/dataset_pipeline.yaml](/C:/Users/admin/PycharmProjects/PythonProject4/configs/dataset_pipeline.yaml).

Relative paths resolve from the YAML file location, not the shell working directory.

Key sections:

- `paths`: workspace and output locations
- `ingest`: raw media roots and file extensions
- `frame_extract`: `fps`, `every_n_frames`, `max_frames_per_video`, output format
- `teacher`: backend, teacher model, device, checkpoint options, processor resolution
- `teacher.predict_kwargs.class_prompts`: required mapping from output class to SAM text prompt list
- `filters`: YOLO classes, teacher-class remapping, thresholds, minimum area, NMS
- `split`: train/val/test ratios, seed, source grouping
- `export`: `detect`, `segment`, or `both`
- `logging`: log level and log file

## Default teacher path

The production teacher path is:

```yaml
teacher:
  backend: sam3
  model_name: sam3.1
  predictor_factory: my_teacher.sam3_adapter:create_predictor
  device: auto
  init_kwargs:
    load_from_hf: false
    checkpoint_path: ../sam3.1_multiplex.pt
    hf_repo_id: null
    checkpoint_filename: null
    bpe_path: ../checkpoints/bpe_simple_vocab_16e6.txt.gz
    resolution: 1008
    processor_confidence_threshold: 0.05
    default_min_score: 0.05
  predict_kwargs:
    class_prompts:
      person: [person, pedestrian]
      vehicle: [car, truck, bus, vehicle]
      bicycle: [bicycle, bike]
```

## CLI

```powershell
python -m dataset_pipeline.cli ingest --config configs/dataset_pipeline.yaml
python -m dataset_pipeline.cli extract-frames --config configs/dataset_pipeline.yaml
python -m dataset_pipeline.cli auto-label --config configs/dataset_pipeline.yaml
python -m dataset_pipeline.cli export-yolo --config configs/dataset_pipeline.yaml
python -m dataset_pipeline.cli run-all --config configs/dataset_pipeline.yaml
```

Dry run:

```powershell
python -m dataset_pipeline.cli run-all --config configs/dataset_pipeline.yaml --dry-run
```

## Outputs

After `export-yolo`, the main outputs are:

- `workspace/.../intermediate/teacher_outputs/*.json`
- `workspace/.../exports/<dataset_name>/detect/...`
- `workspace/.../exports/<dataset_name>/segment/...`
- `workspace/.../reports/dataset_report.json`
- `workspace/.../reports/dataset_report.md`

Each exported task contains:

- `images/train`, `images/val`, `images/test`
- `labels/train`, `labels/val`, `labels/test`
- `dataset.yaml`

## Train YOLO26

Detection:

```powershell
yolo detect train data=workspace/dataset_pipeline/exports/midnight_teacher_dataset/detect/dataset.yaml model=yolo26n.pt imgsz=640 epochs=100 batch=16
```

Segmentation:

```powershell
yolo segment train data=workspace/dataset_pipeline/exports/midnight_teacher_dataset/segment/dataset.yaml model=yolo26n-seg.pt imgsz=640 epochs=100 batch=16
```

## Validation

The repo includes a real SAM 3.1 smoke-validation path:

```powershell
python scripts/run_sam3_smoke_validation.py
```

That script:

- runs the full pipeline with the real SAM 3.1 teacher
- exports a segmentation dataset
- trains `yolo26n-seg.pt` for one epoch as the student model
- verifies that trained weights differ from the starting weights
- writes `validation_workspace/sam3_smoke/validation_summary.json`

## Tests

```powershell
python -m unittest discover -s tests -v
```
