"""
Tests for src/download_videos_service.py
"""

import os
import sys
import runpy
import pytest
from unittest.mock import MagicMock, patch

os.environ.setdefault("LOCAL_RUNTIME", "true")
os.environ.setdefault("DB_CONNECTION_STRING", "postgresql://fake/fake")
os.environ.setdefault("DB_RO_CONNECTION_STRING", "postgresql://fake/fake")

# Stub heavy script dependencies before the service module is imported
sys.modules.setdefault("tqdm", MagicMock())
sys.modules.setdefault("scripts.download_videos", MagicMock(run_batch=MagicMock()))

from src.download_videos_service import app


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


# ---------------------------------------------------------------------------
# Health endpoints
# ---------------------------------------------------------------------------

class TestHealth:
    """Tests for health check endpoints."""

    def test_health_live_returns_200(self, client):
        """Test /health/live returning 200 with UP status."""
        resp = client.get("/health/live")
        assert resp.status_code == 200
        assert resp.get_json()["status"] == "UP"

    def test_health_ready_returns_200(self, client):
        """Test /health/ready returning 200."""
        resp = client.get("/health/ready")
        assert resp.status_code == 200

    def test_health_returns_200(self, client):
        """Test /health returning 200."""
        resp = client.get("/health")
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Cloud logging branch (non-LOCAL_RUNTIME)
# ---------------------------------------------------------------------------

class TestLoggingSetup:
    """Tests for logging initialisation at module load time."""

    def test_cloud_logging_setup_when_no_local_runtime(self):
        """Test Google Cloud Logging setup when LOCAL_RUNTIME is unset."""
        import importlib
        import src.download_videos_service as svc

        env = {k: v for k, v in os.environ.items() if k != "LOCAL_RUNTIME"}
        with patch.dict(os.environ, env, clear=True):
            with patch("google.cloud.logging.Client") as mock_client:
                importlib.reload(svc)
        mock_client.return_value.setup_logging.assert_called_once()


# ---------------------------------------------------------------------------
# __main__ block
# ---------------------------------------------------------------------------

class TestMain:
    """Tests for the __main__ entry point."""

    def test_exits_1_when_env_vars_missing(self):
        """Test exit code 1 when required environment variables are absent."""
        env = {k: v for k, v in os.environ.items()
               if k not in ("DB_CONNECTION_STRING", "DB_RO_CONNECTION_STRING", "VIDEO_BUCKET")}
        with patch.dict(os.environ, env, clear=True):
            with pytest.raises(SystemExit) as exc:
                runpy.run_path("src/download_videos_service.py", run_name="__main__")
        assert exc.value.code == 1

    def test_exits_0_on_successful_run_batch(self):
        """Test exit code 0 after a successful batch run."""
        mock_result = {"downloaded": 2, "unavailable": 0, "failed": 0}
        with patch.dict(os.environ, {
            "DB_CONNECTION_STRING": "postgresql://fake/fake",
            "DB_RO_CONNECTION_STRING": "postgresql://fake/fake",
            "VIDEO_BUCKET": "test-bucket",
        }):
            with patch.dict(sys.modules, {
                "scripts.download_videos": MagicMock(run_batch=MagicMock(return_value=mock_result))
            }):
                with pytest.raises(SystemExit) as exc:
                    runpy.run_path("src/download_videos_service.py", run_name="__main__")
        assert exc.value.code == 0

    def test_exits_1_on_runtime_error_from_run_batch(self):
        """Test exit code 1 when run_batch raises a RuntimeError."""
        with patch.dict(os.environ, {
            "DB_CONNECTION_STRING": "postgresql://fake/fake",
            "DB_RO_CONNECTION_STRING": "postgresql://fake/fake",
            "VIDEO_BUCKET": "test-bucket",
        }):
            with patch.dict(sys.modules, {
                "scripts.download_videos": MagicMock(
                    run_batch=MagicMock(side_effect=RuntimeError("GCS unreachable"))
                )
            }):
                with pytest.raises(SystemExit) as exc:
                    runpy.run_path("src/download_videos_service.py", run_name="__main__")
        assert exc.value.code == 1
