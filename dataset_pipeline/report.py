from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _markdown_for_summary(summary: dict[str, Any]) -> str:
    lines = [
        "# Dataset Pipeline Report",
        "",
        f"- Generated at: {summary.get('generated_at', 'n/a')}",
        f"- Config: {summary.get('config_path', 'n/a')}",
        f"- Dry run: {summary.get('dry_run', False)}",
        f"- Teacher outputs: {summary.get('total_teacher_outputs', 0)}",
        f"- Accepted samples: {summary.get('accepted_samples', 0)}",
        f"- Rejected samples: {len(summary.get('rejected_samples', []))}",
        f"- Teacher output errors: {len(summary.get('teacher_output_errors', []))}",
        f"- Export errors: {len(summary.get('export_errors', []))}",
        "",
        "## Splits",
        "",
    ]

    for split_name, count in summary.get("splits", {}).items():
        lines.append(f"- {split_name}: {count}")

    lines.extend(["", "## Filter Summary", ""])
    filter_summary = summary.get("filter_summary", {})
    for key, value in filter_summary.items():
        lines.append(f"- {key}: {value}")

    lines.extend(["", "## Output Tasks", ""])
    for task_name, task_summary in summary.get("tasks", {}).items():
        lines.append(f"### {task_name}")
        lines.append(f"- Dataset root: {task_summary.get('dataset_root')}")
        lines.append(f"- dataset.yaml: {task_summary.get('dataset_yaml')}")
        lines.append(f"- Split counts: {task_summary.get('split_counts')}")
        lines.append(f"- Class distribution: {task_summary.get('class_distribution')}")
        lines.append("")

    if summary.get("rejected_samples"):
        lines.extend(["## Rejected Samples", ""])
        for item in summary["rejected_samples"]:
            lines.append(f"- {item.get('sample_id')}: {item.get('reason')}")

    if summary.get("teacher_output_errors"):
        lines.extend(["", "## Teacher Output Errors", ""])
        for item in summary["teacher_output_errors"]:
            lines.append(f"- {item.get('teacher_output_path')}: {item.get('error')}")

    if summary.get("export_errors"):
        lines.extend(["", "## Export Errors", ""])
        for item in summary["export_errors"]:
            lines.append(
                f"- task={item.get('task')} split={item.get('split')} sample={item.get('sample_id')}: {item.get('error')}"
            )

    return "\n".join(lines).rstrip() + "\n"


def write_report(summary: dict[str, Any], json_path: Path, markdown_path: Path) -> None:
    json_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    markdown_path.write_text(_markdown_for_summary(summary), encoding="utf-8")
