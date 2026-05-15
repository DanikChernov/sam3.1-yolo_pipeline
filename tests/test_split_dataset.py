from __future__ import annotations

import unittest

from dataset_pipeline.split_dataset import split_samples


class SplitDatasetTests(unittest.TestCase):
    def test_split_is_reproducible_and_grouped(self) -> None:
        samples = [
            {"sample_id": "a-1", "group_key": "a"},
            {"sample_id": "a-2", "group_key": "a"},
            {"sample_id": "b-1", "group_key": "b"},
            {"sample_id": "c-1", "group_key": "c"},
            {"sample_id": "d-1", "group_key": "d"},
        ]

        first = split_samples(samples, 0.5, 0.25, 0.25, seed=42, group_by_source=True)
        second = split_samples(samples, 0.5, 0.25, 0.25, seed=42, group_by_source=True)

        self.assertEqual(first, second)

        sample_to_split = {}
        for split_name, split_samples_list in first.items():
            for item in split_samples_list:
                sample_to_split[item["sample_id"]] = split_name

        self.assertEqual(sample_to_split["a-1"], sample_to_split["a-2"])


if __name__ == "__main__":
    unittest.main()
