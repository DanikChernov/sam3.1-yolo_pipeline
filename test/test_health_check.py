"""
Tests for health_check module.
"""

import pytest
from unittest.mock import patch, MagicMock

from src.health_check import validate_environment_variables, perform_health_check, REQUIRED_ENV_VARS


class TestValidateEnvironmentVariables:
    """Tests for validate_environment_variables function."""

    def test_validate_all_variables_present(self, mock_environment_variables):
        """Test validation when all required variables are present."""
        is_valid, missing_vars = validate_environment_variables()

        assert is_valid is True
        assert len(missing_vars) == 0

    def test_validate_missing_variables(self, monkeypatch):
        """Test validation when some variables are missing."""

        for var in REQUIRED_ENV_VARS:
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv("VIDEO_BUCKET", "test-bucket")

        is_valid, missing_vars = validate_environment_variables()

        assert is_valid is False
        assert "VIDEO_BUCKET" not in missing_vars
        assert "DB_CONNECTION_STRING" in missing_vars
        assert "TOPIC_WO_STATUS_EVENTS" in missing_vars

    def test_validate_empty_variables(self, monkeypatch):
        """Test validation when variables are set but empty."""
        for var in REQUIRED_ENV_VARS:
            monkeypatch.delenv(var, raising=False)

        is_valid, missing = validate_environment_variables()

        assert is_valid is False
        assert len(missing) == len(REQUIRED_ENV_VARS)
        for var in REQUIRED_ENV_VARS:
            assert var in missing


class TestPerformHealthCheck:
    """Tests for perform_health_check function."""

    @patch("src.health_check.check_gcs_access")
    @patch("src.health_check.engine_trajectory")
    @patch("src.health_check.engine_artifacts")
    def test_perform_health_check_all_up(
        self,
        mock_engine_artifacts,
        mock_engine_trajectory,
        mock_gcs,
        mock_environment_variables,
    ):
        """Test health check when all components are up."""
        # Mock database engines
        mock_engine_artifacts.connect.return_value.__enter__.return_value.execute = MagicMock()
        mock_engine_trajectory.connect.return_value.__enter__.return_value.execute = MagicMock()
        # Mock external checks
        mock_gcs.return_value = "connected"

        status = perform_health_check()

        assert status["status"] == "UP"
        assert status["db_status"] == "connected"
        assert status["db_ro_status"] == "connected"
        assert status["gcs_status"] == "connected"
        assert status["pubsub_status"] == "connected"
        assert status["env_vars_status"] == "all_defined"

    @patch("src.health_check.check_gcs_access")
    @patch("src.health_check.engine_trajectory")
    @patch("src.health_check.engine_artifacts")
    def test_perform_health_check_db_error(
        self,
        mock_engine_artifacts,
        mock_engine_trajectory,
        mock_gcs,
        mock_environment_variables,
    ):
        """Test health check when database has errors."""
        mock_engine_artifacts.connect.return_value.__enter__.return_value.execute.side_effect = Exception(
            "DB connection refused"
        )
        mock_engine_trajectory.connect.return_value.__enter__.return_value.execute = MagicMock()
        mock_gcs.return_value = "connected"

        status = perform_health_check()

        assert status["status"] == "DOWN"
        assert status["db_status"].startswith("error:")
        assert "DB connection refused" in status["db_status"]
        assert status["db_ro_status"] == "connected"

    @patch("src.health_check.check_gcs_access")
    @patch("src.health_check.engine_trajectory")
    def test_perform_health_check_db_not_configured(
        self,
        mock_engine_trajectory,
        mock_gcs,
        mock_environment_variables,
    ):
        """Test health check when database is not configured."""
        with patch("src.health_check.engine_artifacts", None):
            mock_engine_trajectory.connect.return_value.__enter__.return_value.execute = MagicMock()
            mock_gcs.return_value = "connected"

            status = perform_health_check()

        assert status["status"] == "DOWN"
        assert status["db_status"] == "not_configured"

    @patch("src.health_check.check_gcs_access")
    @patch("src.health_check.engine_trajectory")
    @patch("src.health_check.engine_artifacts")
    def test_perform_health_check_db_ro_error(
        self,
        mock_engine_artifacts,
        mock_engine_trajectory,
        mock_gcs,
        mock_environment_variables,
    ):
        """Test health check when environment variables are missing."""
        # Remove some environment variables
        mock_engine_artifacts.connect.return_value.__enter__.return_value.execute = MagicMock()
        mock_engine_trajectory.connect.return_value.__enter__.return_value.execute.side_effect = Exception(
            "RO DB connection refused"
        )
        mock_gcs.return_value = "connected"

        status = perform_health_check()

        assert status["status"] == "DOWN"
        assert status["db_status"] == "connected"
        assert status["db_ro_status"].startswith("error:")
        assert "RO DB connection refused" in status["db_ro_status"]

    @patch("src.health_check.check_gcs_access")
    @patch("src.health_check.engine_artifacts")
    def test_perform_health_check_db_trajectory_not_configured(
        self,
        mock_engine_artifacts,
        mock_gcs,
        mock_environment_variables,
    ):
        """Test db status while engine trajectory being None."""
        mock_engine_artifacts.connect.return_value.__enter__.return_value.execute = MagicMock()
        with patch("src.health_check.engine_trajectory", None):
            mock_gcs.return_value = "connected"

            status = perform_health_check()

        assert status["status"] == "DOWN"
        assert status["db_ro_status"] == "not_configured"

    @patch("src.health_check.check_gcs_access")
    @patch("src.health_check.engine_trajectory")
    @patch("src.health_check.engine_artifacts")
    def test_perform_health_check_gcs_error(
        self,
        mock_engine_artifacts,
        mock_engine_trajectory,
        mock_gcs,
        mock_environment_variables,
    ):
        """Test health check when GCS has errors."""
        mock_engine_artifacts.connect.return_value.__enter__.return_value.execute = MagicMock()
        mock_engine_trajectory.connect.return_value.__enter__.return_value.execute = MagicMock()
        mock_gcs.return_value = "error: Connection failed"

        status = perform_health_check()

        assert status["status"] == "DOWN"
        assert status["gcs_status"] == "error: Connection failed"

    @patch("src.health_check.check_gcs_access")
    @patch("src.health_check.engine_trajectory")
    @patch("src.health_check.engine_artifacts")
    def test_perform_health_check_missing_env_vars(
        self,
        mock_engine_artifacts,
        mock_engine_trajectory,
        mock_gcs,
        monkeypatch,
    ):
        """Test missing env vars appears in env_vars_status."""
        monkeypatch.delenv("VIDEO_BUCKET", raising=False)
        monkeypatch.delenv("DB_CONNECTION_STRING", raising=False)

        mock_engine_artifacts.connect.return_value.__enter__.return_value.execute = MagicMock()
        mock_engine_trajectory.connect.return_value.__enter__.return_value.execute = MagicMock()
        mock_gcs.return_value = "connected"

        status = perform_health_check()

        assert status["status"] == "DOWN"
        assert "missing" in status["env_vars_status"]
        assert "VIDEO_BUCKET" in status["env_vars_status"]
        assert "DB_CONNECTION_STRING" in status["env_vars_status"]
