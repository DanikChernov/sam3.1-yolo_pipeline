from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path


class TrainingScriptTests(unittest.TestCase):
    def test_script_help_runs_with_repo_imports_available(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        result = subprocess.run(
            [sys.executable, str(repo_root / "scripts" / "run_yolo_training.py"), "--help"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertIn("Run YOLO training", result.stdout)


if __name__ == "__main__":
    unittest.main()
