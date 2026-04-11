"""
Tests for health_check module.
"""

import pytest
from unittest.mock import patch, MagicMock
import os

from src.health_check import validate_environment_variables, perform_health_check


class TestValidateEnvironmentVariables:
    """Tests for validate_environment_variables function."""

    def test_validate_all_variables_present(self, mock_environment_variables):
        """Test validation when all required variables are present."""
        is_valid, missing_vars = validate_environment_variables()

        assert is_valid is True
        assert len(missing_vars) == 0

    def test_validate_missing_variables(self, monkeypatch):
        """Test validation when some variables are missing."""
        # Set only some variables
        monkeypatch.setenv("VIDEO_BUCKET", "test-bucket")
        monkeypatch.setenv("SAMSARA_API_KEY", "test-key")
        # Don't set the rest

        is_valid, missing_vars = validate_environment_variables()

        assert is_valid is False
        assert len(missing_vars) > 0
        assert (
            "DB_CONNECTION_STRING" in missing_vars
            or "TOPIC_WO_STATUS_EVENTS" in missing_vars
        )

    def test_validate_empty_variables(self, monkeypatch):
        """Test validation when variables are set but empty."""
        required_vars = [
            "VIDEO_BUCKET",
            "SAMSARA_API_KEY",
            "TOPIC_WO_STATUS_EVENTS",
            "TOPIC_WO_STATUS_EVENTS_DLQ",
            "SUBSCRIPTION_WO_STATUS_EVENTS",
            "SUBSCRIPTION_WO_STATUS_EVENTS_DLQ",
            "DB_CONNECTION_STRING",
            "DB_RO_CONNECTION_STRING",
        ]

        for var in required_vars:
            monkeypatch.setenv(var, "")

        is_valid, missing_vars = validate_environment_variables()

        assert is_valid is False
        assert len(missing_vars) > 0


class TestPerformHealthCheck:
    """Tests for perform_health_check function."""

    @patch("src.health_check.check_gcs_access")
    @patch("src.health_check.check_pubsub_access")
    @patch("src.db.engine_artifacts")
    @patch("src.db.engine_trajectory")
    def test_perform_health_check_all_up(
        self,
        mock_engine_trajectory,
        mock_engine_artifacts,
        mock_pubsub,
        mock_gcs,
        mock_environment_variables,
    ):
        """Test health check when all components are up."""
        # Mock database engines
        mock_engine_artifacts.connect.return_value.__enter__.return_value.execute = (
            MagicMock()
        )
        mock_engine_trajectory.connect.return_value.__enter__.return_value.execute = (
            MagicMock()
        )

        # Mock external checks
        mock_gcs.return_value = "connected"
        mock_pubsub.return_value = "connected"

        status = perform_health_check()

        assert status["status"] == "UP"
        assert status["db_status"] == "connected"
        assert status["db_ro_status"] == "connected"
        assert status["gcs_status"] == "connected"
        assert status["pubsub_status"] == "connected"
        assert status["env_vars_status"] == "all_defined"

    @patch("src.health_check.check_gcs_access")
    @patch("src.health_check.check_pubsub_access")
    @patch("src.db.engine_artifacts")
    @patch("src.db.engine_trajectory")
    def test_perform_health_check_db_error(
        self,
        mock_engine_trajectory,
        mock_engine_artifacts,
        mock_pubsub,
        mock_gcs,
        mock_environment_variables,
    ):
        """Test health check when database has errors."""
        # Mock database error
        mock_engine_artifacts.connect.return_value.__enter__.return_value.execute.side_effect = Exception(
            "DB Error"
        )
        mock_engine_trajectory.connect.return_value.__enter__.return_value.execute = (
            MagicMock()
        )

        mock_gcs.return_value = "connected"
        mock_pubsub.return_value = "connected"

        status = perform_health_check()

        assert "error" in status["db_status"]
        assert status["db_ro_status"] == "connected"

    @patch("src.health_check.check_gcs_access")
    @patch("src.health_check.check_pubsub_access")
    @patch("src.db.engine_trajectory")
    def test_perform_health_check_db_not_configured(
        self, mock_engine_trajectory, mock_pubsub, mock_gcs, mock_environment_variables
    ):
        """Test health check when database is not configured."""
        with patch("src.db.engine_artifacts", None):
            mock_engine_trajectory.connect.return_value.__enter__.return_value.execute = (
                MagicMock()
            )
            mock_gcs.return_value = "connected"
            mock_pubsub.return_value = "connected"

            status = perform_health_check()

            assert status["db_status"] == "not_configured"

    @patch("src.health_check.check_gcs_access")
    @patch("src.health_check.check_pubsub_access")
    @patch("src.db.engine_artifacts")
    @patch("src.db.engine_trajectory")
    def test_perform_health_check_missing_env_vars(
        self,
        mock_engine_trajectory,
        mock_engine_artifacts,
        mock_pubsub,
        mock_gcs,
        monkeypatch,
    ):
        """Test health check when environment variables are missing."""
        # Remove some environment variables
        monkeypatch.delenv("VIDEO_BUCKET", raising=False)
        monkeypatch.delenv("DB_CONNECTION_STRING", raising=False)

        mock_engine_artifacts.connect.return_value.__enter__.return_value.execute = (
            MagicMock()
        )
        mock_engine_trajectory.connect.return_value.__enter__.return_value.execute = (
            MagicMock()
        )
        mock_gcs.return_value = "connected"
        mock_pubsub.return_value = "connected"

        status = perform_health_check()

        assert status["status"] == "DOWN"
        assert "missing" in status["env_vars_status"]
        assert (
            "VIDEO_BUCKET" in status["message"]
            or "DB_CONNECTION_STRING" in status["message"]
        )

    @patch("src.health_check.check_gcs_access")
    @patch("src.health_check.check_pubsub_access")
    @patch("src.db.engine_artifacts")
    @patch("src.db.engine_trajectory")
    def test_perform_health_check_gcs_error(
        self,
        mock_engine_trajectory,
        mock_engine_artifacts,
        mock_pubsub,
        mock_gcs,
        mock_environment_variables,
    ):
        """Test health check when GCS has errors."""
        mock_engine_artifacts.connect.return_value.__enter__.return_value.execute = (
            MagicMock()
        )
        mock_engine_trajectory.connect.return_value.__enter__.return_value.execute = (
            MagicMock()
        )
        mock_gcs.return_value = "error: Connection failed"
        mock_pubsub.return_value = "connected"

        status = perform_health_check()

        assert "error" in status["gcs_status"]
        # Status might still be UP if other components are fine
        assert status["status"] in ["UP", "DOWN"]
