"""
Tests for db module.
"""

import pytest
import uuid
from datetime import date, datetime, timezone, timedelta
from unittest.mock import MagicMock, patch, Mock
from sqlalchemy.exc import OperationalError

from src.db import (
    get_driver_locations,
    check_video_artifact_exists,
    create_video_artifact,
    set_video_artifact_status,
    update_video_artifact_metadata,
    get_pending_video_artifacts,
)
from src.data_models import VideoArtifact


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
    def test_get_driver_locations_no_session(self, mock_environment_variables):
        """Test getting driver locations when session is not configured."""
        business_id = uuid.uuid4()
        route_id = uuid.uuid4()
        service_date = "2024-01-01"
        min_time = datetime.now(timezone.utc)
        max_time = datetime.now(timezone.utc)

        results = get_driver_locations(
            business_id, route_id, service_date, min_time, max_time
        )

        assert results == []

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

        with pytest.raises(OperationalError):
            get_driver_locations(
                business_id, route_id, service_date, min_time, max_time
            )

        # Should have attempted multiple times (retry logic)
        assert mock_session.query.call_count > 1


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

        assert result is True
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

        assert result is False

    @patch("src.db.SessionArtifacts", None)
    def test_check_video_artifact_exists_no_session(self, mock_environment_variables):
        """Test when session is not configured."""
        work_order_id = uuid.uuid4()
        result = check_video_artifact_exists(work_order_id)

        assert result is False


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
    def test_create_video_artifact_no_session(self, mock_environment_variables):
        """Test when session is not configured."""
        message_data = {
            "work_order_id": uuid.uuid4(),
            "business_id": uuid.uuid4(),
            "route_id": uuid.uuid4(),
            "account_id": uuid.uuid4(),
            "service_date": date.today(),
            "file_path": "test/video.mp4",
        }

        # Should not raise, just log and return
        create_video_artifact(message_data)

    @patch("src.db.SessionArtifacts")
    def test_create_video_artifact_rollback_on_error(
        self, mock_session_class, mock_environment_variables
    ):
        """Test that rollback is called on error."""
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

        with pytest.raises(Exception):
            create_video_artifact(message_data)

        mock_session.rollback.assert_called_once()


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
        self, mock_session_class, mock_environment_variables
    ):
        """Test setting status when artifact not found."""
        mock_session = MagicMock()
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.first.return_value = None
        mock_session_class.return_value = mock_session

        work_order_id = uuid.uuid4()
        set_video_artifact_status(work_order_id, "completed")

        # Should not raise, just log warning
        mock_session.commit.assert_not_called()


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
        mock_query.filter.return_value = mock_query
        mock_query.all.return_value = [mock_artifact1, mock_artifact2]
        mock_session_class.return_value = mock_session

        results = get_pending_video_artifacts(days=3)

        assert len(results) == 2
        mock_session.close.assert_called_once()

    @patch("src.db.SessionArtifacts", None)
    def test_get_pending_video_artifacts_no_session(self, mock_environment_variables):
        """Test when session is not configured."""
        results = get_pending_video_artifacts(days=3)

        assert results == []

    @patch("src.db.SessionArtifacts")
    def test_get_pending_video_artifacts_custom_days(
        self, mock_session_class, mock_environment_variables
    ):
        """Test with custom days parameter."""
        mock_session = MagicMock()
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.all.return_value = []
        mock_session_class.return_value = mock_session

        results = get_pending_video_artifacts(days=7)

        assert results == []
        # Verify filter was called (checking date cutoff)
        assert mock_query.filter.called
