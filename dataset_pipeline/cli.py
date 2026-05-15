from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from dataset_pipeline.config import PipelineConfig, load_config
from dataset_pipeline.export_yolo import export_yolo_dataset
from dataset_pipeline.frame_extract import extract_frames
from dataset_pipeline.ingest import ingest_sources
from dataset_pipeline.teacher_model import run_teacher_inference


def _shutdown_logging() -> None:
    root_logger = logging.getLogger()
    handlers = list(root_logger.handlers)
    for handler in handlers:
        handler.flush()
        handler.close()
        root_logger.removeHandler(handler)
    logging.shutdown()


def _configure_logging(config: PipelineConfig) -> None:
    handlers: list[logging.Handler] = []

    if config.logging.log_to_console:
        handlers.append(logging.StreamHandler(sys.stdout))

    if not config.dry_run:
        config.paths.logs_dir.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(config.log_file_path, encoding="utf-8"))

    logging.basicConfig(
        level=getattr(logging, config.logging.level, logging.INFO),
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        handlers=handlers,
        force=True,
    )


def _load_runtime_config(config_path: str, dry_run_override: bool) -> PipelineConfig:
    config = load_config(config_path)
    if dry_run_override:
        config = config.with_dry_run(True)
    _configure_logging(config)
    return config


def _common_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser], name: str, help_text: str) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(name, help=help_text)
    parser.add_argument("--config", required=True, help="Path to the pipeline YAML config.")
    parser.add_argument("--dry-run", action="store_true", help="Plan actions without writing artifacts.")
    return parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Dataset generation pipeline for YOLO fine-tuning.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    _common_parser(subparsers, "ingest", "Copy and deduplicate raw images and videos into the workspace.")
    _common_parser(subparsers, "extract-frames", "Extract frames from ingested videos.")
    _common_parser(subparsers, "auto-label", "Run teacher inference and store normalized JSON outputs.")
    _common_parser(subparsers, "export-yolo", "Filter, split, and export YOLO-ready datasets.")
    _common_parser(subparsers, "run-all", "Run ingest, frame extraction, teacher inference, and YOLO export.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        config = _load_runtime_config(args.config, args.dry_run)

        if args.command == "ingest":
            ingest_sources(config)
        elif args.command == "extract-frames":
            extract_frames(config)
        elif args.command == "auto-label":
            run_teacher_inference(config)
        elif args.command == "export-yolo":
            export_yolo_dataset(config)
        elif args.command == "run-all":
            ingest_sources(config)
            extract_frames(config)
            run_teacher_inference(config)
            export_yolo_dataset(config)
        else:
            parser.error(f"Unsupported command: {args.command}")
    except Exception as exc:  # pragma: no cover - CLI exit path
        logging.getLogger(__name__).exception("Pipeline command failed: %s", exc)
        return 1
    finally:
        _shutdown_logging()

    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
