"""
Tests for db module.
"""

import importlib
import os

import pytest
import uuid
from datetime import date, datetime, timezone, timedelta
from unittest.mock import MagicMock, patch, Mock
import tenacity
from sqlalchemy.exc import OperationalError

import src.db as db_module
from src.db import (
    get_driver_locations,
    check_video_artifact_exists,
    create_video_artifact,
    set_video_artifact_status,
    set_video_artifact_file_path,
    prepend_video_artifact_file_path,
    update_video_artifact_metadata,
    get_pending_video_artifacts,
    get_business_name,
)
from src.data_models import VideoArtifact


class TestDatabaseEngineSetup:
    """Tests for module-level RW/RO engine initialisation.

    These lines run at import time, so each test reloads src.db inside a
    patched environment and then restores a clean state in teardown.
    sqlalchemy.create_engine is patched at the sqlalchemy level so the
    'from sqlalchemy import create_engine' re-binding during reload picks up
    the mock.
    """

    def teardown_method(self):
        """Reload db module with no connection strings to restore clean state."""
        os.environ.pop("DB_CONNECTION_STRING", None)
        os.environ.pop("DB_RO_CONNECTION_STRING", None)
        importlib.reload(db_module)

    def test_rw_engine_created_logs_info(self, caplog):
        """Test that a successful RW engine creation logs the info message."""
        import logging

        with patch.dict(os.environ, {"DB_CONNECTION_STRING": "postgresql://test/db"}):
            with patch("sqlalchemy.create_engine"):
                with patch("sqlalchemy.orm.sessionmaker"):
                    with caplog.at_level(logging.INFO, logger="src.db"):
                        importlib.reload(db_module)

        assert "Database engine_artifacts (RW) created." in caplog.text

    def test_rw_engine_creation_failure_logs_error(self, caplog):
        """Test that a failed RW engine creation logs the error message"""
        import logging

        with patch.dict(os.environ, {"DB_CONNECTION_STRING": "postgresql://test/db"}):
            with patch("sqlalchemy.create_engine", side_effect=Exception("Bad connection")):
                with caplog.at_level(logging.ERROR, logger="src.db"):
                    importlib.reload(db_module)

        assert "Failed to create database engine_artifacts (RW): Bad connection" in caplog.text

    def test_ro_engine_created_logs_info(self, caplog):
        """Test that a successful RO engine creation logs the info message"""
        import logging

        with patch.dict(os.environ, {"DB_RO_CONNECTION_STRING": "postgresql://test/db_ro"}):
            with patch("sqlalchemy.create_engine"):
                with patch("sqlalchemy.orm.sessionmaker"):
                    with caplog.at_level(logging.INFO, logger="src.db"):
                        importlib.reload(db_module)

        assert "Database engine (RO) created." in caplog.text

    def test_ro_engine_creation_failure_logs_error(self, caplog):
        """Test that a failed RO engine creation logs the error message"""
        import logging

        with patch.dict(os.environ, {"DB_RO_CONNECTION_STRING": "postgresql://test/db_ro"}):
            with patch("sqlalchemy.create_engine", side_effect=Exception("Bad connection")):
                with caplog.at_level(logging.ERROR, logger="src.db"):
                    importlib.reload(db_module)

        assert "Failed to create database engine (RO): Bad connection" in caplog.text


class TestGetDriverLocations:
    """Tests for get_driver_locations function."""

    @patch("src.db.SessionTrajectory")
    def test_get_driver_locations_success(
        self, mock_session_class, mock_environment_variables
    ):
        """Test successfully getting driver locations."""
        # Setup mock session
        mock_session = MagicMock()
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.all.return_value = [
            ("POINT(-71.0589 42.3601)", 1234567890000),
            ("POINT(-71.0590 42.3602)", 1234567891000),
        ]
        mock_session_class.return_value = mock_session

        business_id = uuid.uuid4()
        route_id = uuid.uuid4()
        service_date = "2024-01-01"
        min_time = datetime.now(timezone.utc) - timedelta(minutes=30)
        max_time = datetime.now(timezone.utc) + timedelta(minutes=30)

        results = get_driver_locations(
            business_id, route_id, service_date, min_time, max_time
        )

        assert len(results) == 2
        assert results[0]["geo_location"] == "POINT(-71.0589 42.3601)"
        assert results[0]["location_timestamp"] == 1234567890000
        mock_session.close.assert_called_once()

    @patch("src.db.SessionTrajectory", None)
    def test_get_driver_locations_no_session(self, mock_environment_variables, caplog):
        """Test getting driver locations when session is not configured."""
        import logging

        business_id = uuid.uuid4()
        route_id = uuid.uuid4()
        service_date = "2024-01-01"
        min_time = datetime.now(timezone.utc)
        max_time = datetime.now(timezone.utc)

        with caplog.at_level(logging.ERROR, logger="src.db"):
            results = get_driver_locations(
                business_id, route_id, service_date, min_time, max_time
            )

        assert results == []
        assert "RO Database not configured." in caplog.text

    @patch("src.db.SessionTrajectory")
    def test_get_driver_locations_retry_on_error(
        self, mock_session_class, mock_environment_variables
    ):
        """Test that function retries on OperationalError."""
        mock_session = MagicMock()
        mock_session.query.side_effect = OperationalError("Connection lost", None, None)
        mock_session_class.return_value = mock_session

        business_id = uuid.uuid4()
        route_id = uuid.uuid4()
        service_date = "2024-01-01"
        min_time = datetime.now(timezone.utc)
        max_time = datetime.now(timezone.utc)

        with pytest.raises(tenacity.RetryError):
            get_driver_locations(
                business_id, route_id, service_date, min_time, max_time
            )

        # Should have attempted multiple times (retry logic)
        assert mock_session.query.call_count > 1

    @patch("src.db.SessionTrajectory")
    def test_get_driver_locations_set_config_error(
        self, mock_session_class, mock_environment_variables, caplog
    ):
        """Test that set_config failure is logged but the query still runs."""
        import logging

        mock_session = MagicMock()
        mock_session.execute.side_effect = Exception("Config error")
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.all.return_value = [("POINT(-71.0589 42.3601)", 1234567890000)]
        mock_session_class.return_value = mock_session

        with caplog.at_level(logging.ERROR, logger="src.db"):
            results = get_driver_locations(
                uuid.uuid4(), uuid.uuid4(), "2024-01-01",
                datetime.now(timezone.utc), datetime.now(timezone.utc),
            )

        assert len(results) == 1
        assert "Error setting business_id config: Config error" in caplog.text


class TestCheckVideoArtifactExists:
    """Tests for check_video_artifact_exists function."""

    @patch("src.db.SessionArtifacts")
    def test_check_video_artifact_exists_true(
        self, mock_session_class, mock_environment_variables
    ):
        """Test checking when artifact exists."""
        mock_session = MagicMock()
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.first.return_value = MagicMock()  # Returns something (exists)
        mock_session_class.return_value = mock_session

        work_order_id = uuid.uuid4()
        result = check_video_artifact_exists(work_order_id)

        assert result is not None
        mock_session.close.assert_called_once()

    @patch("src.db.SessionArtifacts")
    def test_check_video_artifact_exists_false(
        self, mock_session_class, mock_environment_variables
    ):
        """Test checking when artifact does not exist."""
        mock_session = MagicMock()
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.first.return_value = None  # Does not exist
        mock_session_class.return_value = mock_session

        work_order_id = uuid.uuid4()
        result = check_video_artifact_exists(work_order_id)

        assert result is None

    @patch("src.db.SessionArtifacts", None)
    def test_check_video_artifact_exists_no_session(self, mock_environment_variables, caplog):
        """Test when session is not configured."""
        import logging

        work_order_id = uuid.uuid4()

        with caplog.at_level(logging.WARNING, logger="src.db"):
            result = check_video_artifact_exists(work_order_id)

        assert result is None
        assert "No database session available for check." in caplog.text

    @patch("src.db.SessionArtifacts")
    def test_check_video_artifact_exists_retry_on_error(
        self, mock_session_class, mock_environment_variables
    ):
        """Test that OperationalError triggers retry logic."""
        mock_session = MagicMock()
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.first.side_effect = OperationalError("Connection lost", None, None)
        mock_session_class.return_value = mock_session

        with pytest.raises(tenacity.RetryError):
            check_video_artifact_exists(uuid.uuid4())

        assert mock_query.first.call_count > 1


class TestCreateVideoArtifact:
    """Tests for create_video_artifact function."""

    @patch("src.db.SessionArtifacts")
    def test_create_video_artifact_success(
        self, mock_session_class, mock_environment_variables
    ):
        """Test successfully creating a video artifact."""
        mock_session = MagicMock()
        mock_session_class.return_value = mock_session

        message_data = {
            "work_order_id": uuid.uuid4(),
            "business_id": uuid.uuid4(),
            "route_id": uuid.uuid4(),
            "account_id": uuid.uuid4(),
            "service_date": date.today(),
            "file_path": "test/video.mp4",
            "metadata": {"test": True},
        }

        create_video_artifact(message_data)

        mock_session.add.assert_called_once()
        mock_session.commit.assert_called_once()
        mock_session.close.assert_called_once()

    @patch("src.db.SessionArtifacts", None)
    def test_create_video_artifact_no_session(self, mock_environment_variables, caplog):
        """Test when session is not configured."""
        import logging

        message_data = {
            "work_order_id": uuid.uuid4(),
            "business_id": uuid.uuid4(),
            "route_id": uuid.uuid4(),
            "account_id": uuid.uuid4(),
            "service_date": date.today(),
            "file_path": "test/video.mp4",
        }

        with caplog.at_level(logging.ERROR, logger="src.db"):
            create_video_artifact(message_data)

        assert "Database not configured, skipping DB insertion." in caplog.text

    @patch("src.db.SessionArtifacts")
    def test_create_video_artifact_rollback_on_error(
        self, mock_session_class, mock_environment_variables, caplog
    ):
        """Test that rollback is called on error."""
        import logging

        mock_session = MagicMock()
        mock_session.add.side_effect = Exception("Database error")
        mock_session_class.return_value = mock_session

        message_data = {
            "work_order_id": uuid.uuid4(),
            "business_id": uuid.uuid4(),
            "route_id": uuid.uuid4(),
            "account_id": uuid.uuid4(),
            "service_date": date.today(),
            "file_path": "test/video.mp4",
        }

        with caplog.at_level(logging.ERROR, logger="src.db"):
            with pytest.raises(Exception):
                create_video_artifact(message_data)

        mock_session.rollback.assert_called_once()
        assert "DB Error creating video artifact: Database error" in caplog.text


class TestSetVideoArtifactStatus:
    """Tests for set_video_artifact_status function."""

    @patch("src.db.SessionArtifacts")
    def test_set_video_artifact_status_success(
        self, mock_session_class, mock_environment_variables
    ):
        """Test successfully setting video artifact status."""
        mock_session = MagicMock()
        mock_artifact = MagicMock()
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.first.return_value = mock_artifact
        mock_session_class.return_value = mock_session

        work_order_id = uuid.uuid4()
        set_video_artifact_status(work_order_id, "completed")

        assert mock_artifact.status == "completed"
        mock_session.commit.assert_called_once()

    @patch("src.db.SessionArtifacts")
    def test_set_video_artifact_status_with_error_message(
        self, mock_session_class, mock_environment_variables
    ):
        """Test setting status to failed with error message."""
        mock_session = MagicMock()
        mock_artifact = MagicMock()
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.first.return_value = mock_artifact
        mock_session_class.return_value = mock_session

        work_order_id = uuid.uuid4()
        set_video_artifact_status(work_order_id, "failed", "Test error")

        assert mock_artifact.status == "failed"
        assert mock_artifact.error_message == "Test error"

    @patch("src.db.SessionArtifacts")
    def test_set_video_artifact_status_not_found(
        self, mock_session_class, mock_environment_variables, caplog
    ):
        """Test setting status when artifact not found."""
        import logging

        mock_session = MagicMock()
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.first.return_value = None
        mock_session_class.return_value = mock_session

        work_order_id = uuid.uuid4()
        with caplog.at_level(logging.WARNING, logger="src.db"):
            set_video_artifact_status(work_order_id, "completed")

        mock_session.commit.assert_not_called()
        assert "Video artifact not found for row_id:" in caplog.text

    @patch("src.db.SessionArtifacts", None)
    def test_set_video_artifact_status_no_session(
        self, mock_environment_variables, caplog
    ):
        """Test when session is not configured."""
        import logging

        with caplog.at_level(logging.ERROR, logger="src.db"):
            set_video_artifact_status(uuid.uuid4(), "completed")

        assert "Database not configured, skipping DB update." in caplog.text

    @patch("src.db.SessionArtifacts")
    def test_set_video_artifact_status_rollback_on_error(
        self, mock_session_class, mock_environment_variables, caplog
    ):
        """Test that rollback is called on error."""
        import logging

        mock_session = MagicMock()
        mock_artifact = MagicMock()
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.first.return_value = mock_artifact
        mock_session.commit.side_effect = Exception("Commit failed")
        mock_session_class.return_value = mock_session

        with caplog.at_level(logging.ERROR, logger="src.db"):
            with pytest.raises(Exception):
                set_video_artifact_status(uuid.uuid4(), "completed")

        mock_session.rollback.assert_called_once()
        assert "DB Error updating video artifact status: Commit failed" in caplog.text


class TestSetVideoArtifactFilePath:
    """Tests for set_video_artifact_file_path function."""

    @patch("src.db.SessionArtifacts")
    def test_set_video_artifact_file_path_success(self, mock_session_class, mock_environment_variables):
        """Test successfully setting a file path."""
        mock_session = MagicMock()
        mock_artifact = MagicMock()
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.first.return_value = mock_artifact
        mock_session_class.return_value = mock_session

        set_video_artifact_file_path(uuid.uuid4(), "new/path.mp4")

        assert mock_artifact.file_path == "new/path.mp4"
        mock_session.commit.assert_called_once()
        mock_session.close.assert_called_once()

    @patch("src.db.SessionArtifacts", None)
    def test_set_video_artifact_file_path_no_session(self, mock_environment_variables, caplog):
        """Test when session is not configured."""
        import logging

        with caplog.at_level(logging.ERROR, logger="src.db"):
            set_video_artifact_file_path(uuid.uuid4(), "path.mp4")

        assert "Database not configured, skipping DB update." in caplog.text

    @patch("src.db.SessionArtifacts")
    def test_set_video_artifact_file_path_not_found(self, mock_session_class, mock_environment_variables, caplog):
        """Test warning when artifact is not found."""
        import logging

        mock_session = MagicMock()
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.first.return_value = None
        mock_session_class.return_value = mock_session

        with caplog.at_level(logging.WARNING, logger="src.db"):
            set_video_artifact_file_path(uuid.uuid4(), "path.mp4")

        mock_session.commit.assert_not_called()
        assert "Video artifact not found for row_id:" in caplog.text

    @patch("src.db.SessionArtifacts")
    def test_set_video_artifact_file_path_rollback_on_error(
        self, mock_session_class, mock_environment_variables, caplog
    ):
        """Test that rollback is called on error."""
        import logging

        mock_session = MagicMock()
        mock_artifact = MagicMock()
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.first.return_value = mock_artifact
        mock_session.commit.side_effect = Exception("Commit failed")
        mock_session_class.return_value = mock_session

        with caplog.at_level(logging.ERROR, logger="src.db"):
            with pytest.raises(Exception):
                set_video_artifact_file_path(uuid.uuid4(), "path.mp4")

        mock_session.rollback.assert_called_once()
        assert "DB Error updating video artifact file_path: Commit failed" in caplog.text


class TestPrependVideoArtifactFilePath:
    """Tests for prepend_video_artifact_file_path function."""

    @patch("src.db.SessionArtifacts")
    def test_prepend_video_artifact_file_path_success(
        self, mock_session_class, mock_environment_variables
    ):
        """Test successfully prepending file path of video artifact."""
        mock_session = MagicMock()
        mock_artifact = MagicMock()
        mock_artifact.file_path = "original/path.mp4"
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.first.return_value = mock_artifact
        mock_session_class.return_value = mock_session

        prepend_video_artifact_file_path(uuid.uuid4(), "prefix/")

        assert mock_artifact.file_path == "prefix/original/path.mp4"
        mock_session.commit.assert_called_once()

    @patch("src.db.SessionArtifacts", None)
    def test_prepend_video_artifact_file_path_no_session(self, mock_environment_variables, caplog):
        """Test when session is not configured."""
        import logging

        with caplog.at_level(logging.ERROR, logger="src.db"):
            prepend_video_artifact_file_path(uuid.uuid4(), "prefix/")

        assert "Database not configured, skipping DB update." in caplog.text

    @patch("src.db.SessionArtifacts")
    def test_prepend_video_artifact_file_path_not_found(self, mock_session_class, mock_environment_variables, caplog):
        """Test warning when artifact is not found."""
        import logging

        mock_session = MagicMock()
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.first.return_value = None
        mock_session_class.return_value = mock_session

        with caplog.at_level(logging.WARNING, logger="src.db"):
            prepend_video_artifact_file_path(uuid.uuid4(), "prefix/")

        mock_session.commit.assert_not_called()
        assert "Video artifact not found for work_order_id:" in caplog.text

    @patch("src.db.SessionArtifacts")
    def test_prepend_video_artifact_file_path_rollback_on_error(
        self, mock_session_class, mock_environment_variables, caplog
    ):
        """Test that rollback is called on error."""
        import logging

        mock_session = MagicMock()
        mock_artifact = MagicMock()
        mock_artifact.file_path = "path.mp4"
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.first.return_value = mock_artifact
        mock_session.commit.side_effect = Exception("Commit failed")
        mock_session_class.return_value = mock_session

        with caplog.at_level(logging.ERROR, logger="src.db"):
            with pytest.raises(Exception):
                prepend_video_artifact_file_path(uuid.uuid4(), "prefix/")

        mock_session.rollback.assert_called_once()
        assert "DB Error prepending video artifact file_path: Commit failed" in caplog.text


class TestUpdateVideoArtifactMetadata:
    """Tests for update_video_artifact_metadata function."""

    @patch("src.db.SessionArtifacts")
    def test_update_video_artifact_metadata_success(
        self, mock_session_class, mock_environment_variables
    ):
        """Test successfully updating video artifact metadata."""
        mock_session = MagicMock()
        mock_artifact = MagicMock()
        mock_artifact.metadata_json = {"existing": "data"}
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.first.return_value = mock_artifact
        mock_session_class.return_value = mock_session

        work_order_id = uuid.uuid4()
        new_metadata = {"new": "value"}

        with patch("src.db.flag_modified") as mock_flag:
            update_video_artifact_metadata(work_order_id, "processing", new_metadata)

            mock_flag.assert_called_once()
            mock_session.commit.assert_called_once()

    @patch("src.db.SessionArtifacts")
    def test_update_video_artifact_metadata_new_metadata(
        self, mock_session_class, mock_environment_variables
    ):
        """Test updating when artifact has no existing metadata."""
        mock_session = MagicMock()
        mock_artifact = MagicMock()
        mock_artifact.metadata_json = None
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.first.return_value = mock_artifact
        mock_session_class.return_value = mock_session

        work_order_id = uuid.uuid4()
        new_metadata = {"new": "value"}

        update_video_artifact_metadata(work_order_id, "processing", new_metadata)

        assert mock_artifact.metadata_json == new_metadata
        mock_session.commit.assert_called_once()

    @patch("src.db.SessionArtifacts", None)
    def test_update_video_artifact_metadata_no_session(
        self, mock_environment_variables, caplog
    ):
        """Test when session is not configured."""
        import logging

        with caplog.at_level(logging.ERROR, logger="src.db"):
            update_video_artifact_metadata(uuid.uuid4(), "processing")

        assert "Database not configured, skipping DB update." in caplog.text

    @patch("src.db.SessionArtifacts")
    def test_update_video_artifact_metadata_not_found(
        self, mock_session_class, mock_environment_variables, caplog
    ):
        """Test warning when artifact is not found."""
        import logging

        mock_session = MagicMock()
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.first.return_value = None
        mock_session_class.return_value = mock_session

        with caplog.at_level(logging.WARNING, logger="src.db"):
            update_video_artifact_metadata(uuid.uuid4(), "processing")

        mock_session.commit.assert_not_called()
        assert "Video artifact not found for row_id:" in caplog.text

    @patch("src.db.SessionArtifacts")
    def test_update_video_artifact_metadata_updates_file_path(
        self, mock_session_class, mock_environment_variables
    ):
        """Test that file path is updated when provided."""
        mock_session = MagicMock()
        mock_artifact = MagicMock()
        mock_artifact.metadata_json = None
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.first.return_value = mock_artifact
        mock_session_class.return_value = mock_session

        update_video_artifact_metadata(uuid.uuid4(), "completed", file_path="new/path.mp4")

        assert mock_artifact.file_path == "new/path.mp4"
        mock_session.commit.assert_called_once()

    @patch("src.db.SessionArtifacts")
    def test_update_video_artifact_metadata_rollback_on_error(
        self, mock_session_class, mock_environment_variables, caplog
    ):
        """Test that rollback is called on error."""
        import logging

        mock_session = MagicMock()
        mock_artifact = MagicMock()
        mock_artifact.metadata_json = None
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.first.return_value = mock_artifact
        mock_session.commit.side_effect = Exception("Commit failed")
        mock_session_class.return_value = mock_session

        with caplog.at_level(logging.ERROR, logger="src.db"):
            with pytest.raises(Exception):
                update_video_artifact_metadata(uuid.uuid4(), "completed")

        mock_session.rollback.assert_called_once()
        assert "DB Error updating video artifact metadata: Commit failed" in caplog.text


class TestGetBusinessName:
    """Tests for get_business_name function."""

    @patch("src.db.SessionTrajectory")
    def test_get_business_name_success(self, mock_session_class, mock_environment_variables):
        """Test successfully getting business name."""
        mock_session = MagicMock()
        mock_session.execute.return_value.fetchone.return_value = ("Test Corp",)
        mock_session_class.return_value = mock_session

        result = get_business_name(uuid.uuid4())

        assert result == "Test Corp"
        mock_session.close.assert_called_once()

    @patch("src.db.SessionTrajectory", None)
    def test_get_business_name_no_session(self, mock_environment_variables, caplog):
        """Test when session is not configured."""
        import logging

        with caplog.at_level(logging.ERROR, logger="src.db"):
            result = get_business_name(uuid.uuid4())

        assert result is None
        assert "RO Database not configured." in caplog.text

    @patch("src.db.SessionTrajectory")
    def test_get_business_name_not_found(
        self, mock_session_class, mock_environment_variables, caplog
    ):
        """Test warning when business is not found."""
        import logging

        mock_session = MagicMock()
        mock_session.execute.return_value.fetchone.return_value = None
        mock_session_class.return_value = mock_session

        with caplog.at_level(logging.WARNING, logger="src.db"):
            result = get_business_name(uuid.uuid4())

        assert result is None
        assert "No business found for business_id=" in caplog.text

    @patch("src.db.SessionTrajectory")
    def test_get_business_name_retry_on_error(
        self, mock_session_class, mock_environment_variables
    ):
        """Test that OperationalError triggers retry logic."""
        mock_session = MagicMock()
        mock_session.execute.side_effect = OperationalError("Connection lost", None, None)
        mock_session_class.return_value = mock_session

        with pytest.raises(tenacity.RetryError):
            get_business_name(uuid.uuid4())

        assert mock_session.execute.call_count > 1


class TestGetPendingVideoArtifacts:
    """Tests for get_pending_video_artifacts function."""

    @patch("src.db.SessionArtifacts")
    def test_get_pending_video_artifacts_success(
        self, mock_session_class, mock_environment_variables
    ):
        """Test successfully getting pending video artifacts."""
        mock_session = MagicMock()
        mock_artifact1 = MagicMock()
        mock_artifact2 = MagicMock()
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.from_statement.return_value = mock_query
        mock_query.params.return_value = mock_query
        mock_query.all.return_value = [mock_artifact1, mock_artifact2]
        mock_session_class.return_value = mock_session

        results = get_pending_video_artifacts(days=3)

        assert len(results) == 2
        mock_session.close.assert_called_once()

    @patch("src.db.SessionArtifacts", None)
    def test_get_pending_video_artifacts_no_session(self, mock_environment_variables, caplog):
        """Test when session is not configured."""
        import logging

        with caplog.at_level(logging.ERROR, logger="src.db"):
            results = get_pending_video_artifacts(days=3)

        assert results == []
        assert "Database not configured." in caplog.text

    @patch("src.db.SessionArtifacts")
    def test_get_pending_video_artifacts_custom_days(
        self, mock_session_class, mock_environment_variables
    ):
        """Test with custom days parameter."""
        mock_session = MagicMock()
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.from_statement.return_value = mock_query
        mock_query.params.return_value = mock_query
        mock_query.all.return_value = []
        mock_session_class.return_value = mock_session

        results = get_pending_video_artifacts(days=7)

        assert results == []
        mock_query.params.assert_called_once()

    def test_get_pending_video_artifacts_invalid_days(self, mock_environment_variables, caplog):
        """Test with invalid days parameter."""
        import logging

        with caplog.at_level(logging.DEBUG, logger="src.db"):
            results = get_pending_video_artifacts(days=0)

        assert results == []
        assert "Invalid 'days' parameter: 0" in caplog.text

    @patch("src.db.SessionArtifacts")
    def test_get_pending_video_artifacts_retry_on_error(
        self, mock_session_class, mock_environment_variables
    ):
        """Test that OperationalError triggers retry logic."""
        mock_session = MagicMock()
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.from_statement.return_value = mock_query
        mock_query.params.return_value = mock_query
        mock_query.all.side_effect = OperationalError("Connection lost", None, None)
        mock_session_class.return_value = mock_session

        with pytest.raises(tenacity.RetryError):
            get_pending_video_artifacts(days=3)

        assert mock_query.all.call_count > 1
