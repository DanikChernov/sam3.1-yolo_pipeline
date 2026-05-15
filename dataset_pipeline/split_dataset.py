from __future__ import annotations

import random
from collections import defaultdict
from typing import Any, Iterable


def _largest_remainder_counts(total: int, ratios: dict[str, float]) -> dict[str, int]:
    if total == 0:
        return {name: 0 for name in ratios}

    exact = {name: total * ratio for name, ratio in ratios.items()}
    counts = {name: int(value) for name, value in exact.items()}
    remainder = total - sum(counts.values())
    ranked = sorted(ratios, key=lambda name: (exact[name] - counts[name], ratios[name]), reverse=True)
    for name in ranked[:remainder]:
        counts[name] += 1
    return counts


def split_samples(
    samples: Iterable[dict[str, Any]],
    train_ratio: float,
    val_ratio: float,
    test_ratio: float,
    seed: int,
    group_by_source: bool = True,
) -> dict[str, list[dict[str, Any]]]:
    items = list(samples)
    if not items:
        return {"train": [], "val": [], "test": []}

    if group_by_source:
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for sample in items:
            grouped[str(sample["group_key"])].append(sample)
    else:
        grouped = {sample["sample_id"]: [sample] for sample in items}

    group_keys = sorted(grouped)
    random.Random(seed).shuffle(group_keys)
    counts = _largest_remainder_counts(len(group_keys), {"train": train_ratio, "val": val_ratio, "test": test_ratio})

    split_keys = {
        "train": group_keys[: counts["train"]],
        "val": group_keys[counts["train"] : counts["train"] + counts["val"]],
        "test": group_keys[counts["train"] + counts["val"] :],
    }

    splits: dict[str, list[dict[str, Any]]] = {"train": [], "val": [], "test": []}
    for split_name, keys in split_keys.items():
        for key in keys:
            splits[split_name].extend(grouped[key])
        splits[split_name].sort(key=lambda sample: sample["sample_id"])
    return splits
