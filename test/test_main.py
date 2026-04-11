"""
Tests for main Flask application.
"""

import pytest
import uuid
from datetime import datetime, timezone, date
from unittest.mock import patch, MagicMock
from flask import Flask

from src.main import app, shutdown_handler, video_check, health_check


class TestFlaskRoutes:
    """Tests for Flask routes."""

    def test_hello_world(self):
        """Test hello world route."""
        with app.test_client() as client:
            response = client.get("/")
            assert response.status_code == 200
            assert b"Hello, World!" in response.data

    @patch("src.main.get_pending_video_artifacts")
    @patch("src.main.request_media_metadata")
    @patch("src.main.find_matching_video")
    @patch("src.main.download_video")
    @patch("src.main.SessionArtifacts")
    def test_video_check_success(
        self,
        mock_session_class,
        mock_download,
        mock_find_video,
        mock_request_metadata,
        mock_get_pending,
        mock_environment_variables,
    ):
        """Test successful video_check endpoint."""
        # Setup mocks
        mock_artifact = MagicMock()
        mock_artifact.id = uuid.uuid4()
        mock_artifact.metadata_json = {
            "vehicle_id": "vehicle123",
            "start_time": "2024-01-01T12:00:00Z",
            "end_time": "2024-01-01T12:01:00Z",
        }
        mock_artifact.file_path = "test/video.mp4"
        mock_get_pending.return_value = [mock_artifact]

        mock_request_metadata.return_value = [
            {
                "mediaType": "videoHighRes",
                "startTime": "2024-01-01T12:00:00Z",
                "endTime": "2024-01-01T12:01:00Z",
                "urlInfo": {"url": "https://example.com/video.mp4"},
                "availableAtTime": "2024-01-01T12:05:00Z",
            }
        ]

        mock_find_video.return_value = (
            "https://example.com/video.mp4",
            "2024-01-01T12:05:00Z",
        )
        mock_download.return_value = True

        # Mock database session
        mock_session = MagicMock()
        mock_query = MagicMock()
        mock_session.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.first.return_value = mock_artifact
        mock_session_class.return_value = mock_session

        with app.test_client() as client:
            response = client.get("/video_check")

            assert response.status_code == 200
            data = response.get_json()
            assert data["status"] == "success"
            assert data["downloaded"] == 1

    @patch("src.main.get_pending_video_artifacts")
    def test_video_check_no_artifacts(
        self, mock_get_pending, mock_environment_variables
    ):
        """Test video_check with no pending artifacts."""
        mock_get_pending.return_value = []

        with app.test_client() as client:
            response = client.get("/video_check")

            assert response.status_code == 200
            data = response.get_json()
            assert data["processed_artifacts"] == 0

    @patch("src.main.get_pending_video_artifacts")
    def test_video_check_missing_metadata(
        self, mock_get_pending, mock_environment_variables
    ):
        """Test video_check with artifact missing metadata."""
        mock_artifact = MagicMock()
        mock_artifact.id = uuid.uuid4()
        mock_artifact.metadata_json = None
        mock_get_pending.return_value = [mock_artifact]

        with app.test_client() as client:
            response = client.get("/video_check")

            assert response.status_code == 200
            data = response.get_json()
            assert data["failed"] == 1

    @patch("src.main.get_pending_video_artifacts")
    def test_video_check_missing_required_fields(
        self, mock_get_pending, mock_environment_variables
    ):
        """Test video_check with missing required fields in metadata."""
        mock_artifact = MagicMock()
        mock_artifact.id = uuid.uuid4()
        mock_artifact.metadata_json = {
            "vehicle_id": "vehicle123"
        }  # Missing start_time, end_time
        mock_get_pending.return_value = [mock_artifact]

        with app.test_client() as client:
            response = client.get("/video_check")

            assert response.status_code == 200
            data = response.get_json()
            assert data["failed"] == 1

    @patch("src.main.get_pending_video_artifacts")
    @patch("src.main.request_media_metadata")
    def test_video_check_no_media_found(
        self, mock_request_metadata, mock_get_pending, mock_environment_variables
    ):
        """Test video_check when no media is found."""
        mock_artifact = MagicMock()
        mock_artifact.id = uuid.uuid4()
        mock_artifact.metadata_json = {
            "vehicle_id": "vehicle123",
            "start_time": "2024-01-01T12:00:00Z",
            "end_time": "2024-01-01T12:01:00Z",
        }
        mock_get_pending.return_value = [mock_artifact]
        mock_request_metadata.return_value = None

        with app.test_client() as client:
            response = client.get("/video_check")

            assert response.status_code == 200
            data = response.get_json()
            assert data["unavailable"] == 1

    @patch("src.main.get_pending_video_artifacts")
    def test_video_check_exception(self, mock_get_pending, mock_environment_variables):
        """Test video_check when exception occurs."""
        mock_get_pending.side_effect = Exception("Database error")

        with app.test_client() as client:
            response = client.get("/video_check")

            assert response.status_code == 500
            data = response.get_json()
            assert data["status"] == "error"

    @patch("src.main.perform_health_check")
    def test_health_check_route(self, mock_perform, mock_environment_variables):
        """Test health check route."""
        mock_perform.return_value = {
            "status": "UP",
            "message": "Application is running",
            "db_status": "connected",
        }

        with app.test_client() as client:
            response = client.get("/health")

            assert response.status_code == 200
            data = response.get_json()
            assert data["status"] == "UP"

    @patch("src.main.perform_health_check")
    def test_health_check_route_down(self, mock_perform, mock_environment_variables):
        """Test health check route when status is DOWN."""
        mock_perform.return_value = {
            "status": "DOWN",
            "message": "Service unavailable",
        }

        with app.test_client() as client:
            response = client.get("/health")

            assert response.status_code == 503
            data = response.get_json()
            assert data["status"] == "DOWN"

    def test_health_ready_route(self):
        """Test /health/ready route."""
        with patch("src.main.perform_health_check") as mock_perform:
            mock_perform.return_value = {"status": "UP"}
            with app.test_client() as client:
                response = client.get("/health/ready")
                assert response.status_code == 200

    def test_health_live_route(self):
        """Test /health/live route."""
        with patch("src.main.perform_health_check") as mock_perform:
            mock_perform.return_value = {"status": "UP"}
            with app.test_client() as client:
                response = client.get("/health/live")
                assert response.status_code == 200


class TestShutdownHandler:
    """Tests for shutdown_handler function."""

    @patch("src.main.shutdown_subscriber")
    @patch("src.main.sys.exit")
    def test_shutdown_handler(
        self, mock_exit, mock_shutdown, mock_environment_variables
    ):
        """Test shutdown handler."""
        shutdown_handler(2, None)

        mock_shutdown.assert_called_once()
        mock_exit.assert_called_once_with(0)
