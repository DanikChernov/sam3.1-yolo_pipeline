"""
Tests for pubsub module.
"""

import pytest
import json
import uuid
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, MagicMock, Mock
from google.cloud import pubsub_v1
from pydantic import ValidationError

from src.pubsub import (
    process_message,
    callback,
    start_subscriber,
    shutdown_subscriber,
    check_pubsub_access,
    PermanentError,
)
from src.data_models import WorkOrderEvent


class TestProcessMessage:
    """Tests for process_message function."""

    @patch("src.pubsub.check_video_artifact_exists")
    @patch("src.pubsub.create_video_artifact")
    @patch("src.pubsub.get_driver_locations")
    @patch("src.pubsub.convert_locations_to_dataframe")
    @patch("src.pubsub.detect_stops_dbscan")
    @patch("src.pubsub.filter_short_stops")
    @patch("src.pubsub.merge_nearby_stops")
    @patch("src.pubsub.generate_stop_summary")
    @patch("src.pubsub.find_closest_stop_to_work_order")
    @patch("src.pubsub.request_video")
    @patch("src.pubsub.update_video_artifact_metadata")
    def test_process_message_success(
        self,
        mock_update_metadata,
        mock_request_video,
        mock_find_closest,
        mock_generate_summary,
        mock_merge_stops,
        mock_filter_stops,
        mock_detect_stops,
        mock_convert_df,
        mock_get_locations,
        mock_create_artifact,
        mock_check_exists,
        sample_work_order_event,
        sample_trajectory_dataframe,
        mock_environment_variables,
    ):
        """Test successful message processing."""
        # Setup mocks
        mock_check_exists.return_value = False
        mock_get_locations.return_value = [
            {"geo_location": "POINT(-71.05 42.36)", "location_timestamp": 1234567890000}
        ]
        mock_convert_df.return_value = sample_trajectory_dataframe
        mock_detect_stops.return_value = sample_trajectory_dataframe.copy()
        mock_filter_stops.return_value = sample_trajectory_dataframe.copy()
        mock_merge_stops.return_value = sample_trajectory_dataframe.copy()

        summary_df = sample_trajectory_dataframe.copy()
        summary_df["stop_id"] = [0] * len(summary_df)
        summary_df["start_time"] = [1000.0] * len(summary_df)
        summary_df["end_time"] = [1030.0] * len(summary_df)
        summary_df["avg_lat"] = [42.36] * len(summary_df)
        summary_df["avg_lon"] = [-71.05] * len(summary_df)
        summary_df["duration_seconds"] = [30.0] * len(summary_df)
        summary_df["n_points"] = [10] * len(summary_df)
        mock_generate_summary.return_value = summary_df

        mock_find_closest.return_value = {
            "stop_id": 0,
            "start_time": 1000.0,
            "end_time": 1030.0,
            "avg_lat": 42.36,
            "avg_lon": -71.05,
            "distance_meters": 10.0,
            "duration_seconds": 30.0,
            "n_points": 10,
        }

        mock_request_video.return_value = ("retrieval-id-123", 200, "success")

        # Process message
        process_message(sample_work_order_event)

        # Verify calls
        mock_check_exists.assert_called_once()
        mock_create_artifact.assert_called_once()
        mock_get_locations.assert_called_once()
        mock_request_video.assert_called_once()
        mock_update_metadata.assert_called_once()

    @patch("src.pubsub.check_video_artifact_exists")
    @patch("src.pubsub.set_video_artifact_status")
    def test_process_message_artifact_exists(
        self,
        mock_set_status,
        mock_check_exists,
        sample_work_order_event,
        mock_environment_variables,
    ):
        """Test processing when artifact already exists."""
        mock_check_exists.return_value = True

        # Should still process (based on code comment)
        with patch("src.pubsub.get_driver_locations") as mock_get_locations:
            mock_get_locations.return_value = []
            process_message(sample_work_order_event)

        mock_set_status.assert_called_once()

    @patch("src.pubsub.check_video_artifact_exists")
    def test_process_message_missing_work_order_id(
        self, mock_check_exists, mock_environment_variables
    ):
        """Test processing message with missing work_order_id."""
        message_data = {"business_id": uuid.uuid4()}

        with pytest.raises(PermanentError):
            process_message(message_data)

    @patch("src.pubsub.check_video_artifact_exists")
    @patch("src.pubsub.get_driver_locations")
    @patch("src.pubsub.set_video_artifact_status")
    def test_process_message_no_locations(
        self,
        mock_set_status,
        mock_get_locations,
        mock_check_exists,
        sample_work_order_event,
        mock_environment_variables,
    ):
        """Test processing when no driver locations found."""
        mock_check_exists.return_value = False
        mock_get_locations.return_value = []

        with patch("src.pubsub.create_video_artifact") as mock_create:
            process_message(sample_work_order_event)

            mock_set_status.assert_called_once_with(
                sample_work_order_event["work_order_id"], "failed"
            )

    @patch("src.pubsub.check_video_artifact_exists")
    @patch("src.pubsub.get_driver_locations")
    @patch("src.pubsub.convert_locations_to_dataframe")
    @patch("src.pubsub.set_video_artifact_status")
    def test_process_message_empty_dataframe(
        self,
        mock_set_status,
        mock_convert_df,
        mock_get_locations,
        mock_check_exists,
        sample_work_order_event,
        mock_environment_variables,
    ):
        """Test processing when DataFrame conversion results in empty DataFrame."""
        import pandas as pd

        mock_check_exists.return_value = False
        mock_get_locations.return_value = [
            {"geo_location": "test", "location_timestamp": 123}
        ]
        mock_convert_df.return_value = pd.DataFrame()

        with patch("src.pubsub.create_video_artifact"):
            process_message(sample_work_order_event)

            # Should handle empty DataFrame gracefully
            assert True  # If we get here, no exception was raised


class TestCallback:
    """Tests for callback function."""

    @patch("src.pubsub.process_message")
    def test_callback_success(self, mock_process, mock_environment_variables):
        """Test successful callback processing."""
        message = MagicMock()
        message.message_id = "test-message-id"
        message.data = json.dumps(
            {
                "event_type": "work_order.serviced",
                "work_order_id": str(uuid.uuid4()),
                "business_id": str(uuid.uuid4()),
                "route_id": str(uuid.uuid4()),
                "account_id": str(uuid.uuid4()),
                "service_date": "2024-01-01",
                "location_lat": 42.36,
                "location_long": -71.05,
                "container": [],
                "file_path": "test.mp4",
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        ).encode("utf-8")
        message.ack = MagicMock()

        callback(message)

        mock_process.assert_called_once()
        message.ack.assert_called_once()

    def test_callback_invalid_json(self, mock_environment_variables):
        """Test callback with invalid JSON."""
        message = MagicMock()
        message.message_id = "test-message-id"
        message.data = b"invalid json"
        message.ack = MagicMock()

        callback(message)

        # Should ack invalid messages
        message.ack.assert_called_once()

    def test_callback_validation_error(self, mock_environment_variables):
        """Test callback with validation error."""
        message = MagicMock()
        message.message_id = "test-message-id"
        message.data = json.dumps({"invalid": "data"}).encode("utf-8")
        message.ack = MagicMock()

        callback(message)

        # Should ack invalid messages
        message.ack.assert_called_once()

    @patch("src.pubsub.process_message")
    def test_callback_permanent_error(self, mock_process, mock_environment_variables):
        """Test callback with permanent error."""
        message = MagicMock()
        message.message_id = "test-message-id"
        message.data = json.dumps(
            {
                "event_type": "work_order.serviced",
                "work_order_id": str(uuid.uuid4()),
                "business_id": str(uuid.uuid4()),
                "route_id": str(uuid.uuid4()),
                "account_id": str(uuid.uuid4()),
                "service_date": "2024-01-01",
                "location_lat": 42.36,
                "location_long": -71.05,
                "container": [],
                "file_path": "test.mp4",
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        ).encode("utf-8")
        message.ack = MagicMock()

        mock_process.side_effect = PermanentError("Permanent error")

        callback(message)

        # Should ack permanent errors
        message.ack.assert_called_once()

    @patch("src.pubsub.process_message")
    def test_callback_general_exception(self, mock_process, mock_environment_variables):
        """Test callback with general exception."""
        message = MagicMock()
        message.message_id = "test-message-id"
        message.data = json.dumps(
            {
                "event_type": "work_order.serviced",
                "work_order_id": str(uuid.uuid4()),
                "business_id": str(uuid.uuid4()),
                "route_id": str(uuid.uuid4()),
                "account_id": str(uuid.uuid4()),
                "service_date": "2024-01-01",
                "location_lat": 42.36,
                "location_long": -71.05,
                "container": [],
                "file_path": "test.mp4",
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        ).encode("utf-8")
        message.nack = MagicMock()

        mock_process.side_effect = Exception("General error")

        callback(message)

        # Should nack general errors
        message.nack.assert_called_once()


class TestStartSubscriber:
    """Tests for start_subscriber function."""

    @patch("src.pubsub.pubsub_v1.SubscriberClient")
    def test_start_subscriber_success(
        self, mock_client_class, mock_environment_variables
    ):
        """Test successfully starting subscriber."""
        mock_client = MagicMock()
        mock_future = MagicMock()
        mock_client.subscribe.return_value = mock_future
        mock_client_class.return_value = mock_client

        # Mock the result() call to avoid blocking
        mock_future.result.side_effect = KeyboardInterrupt()

        with pytest.raises(KeyboardInterrupt):
            start_subscriber()

        mock_client.subscribe.assert_called_once()

    @patch("src.pubsub.PROJECT_ID", None)
    def test_start_subscriber_no_config(self, mock_environment_variables):
        """Test starting subscriber when configuration is missing."""
        # Should return early without error
        start_subscriber()
        assert True  # If we get here, no exception was raised


class TestShutdownSubscriber:
    """Tests for shutdown_subscriber function."""

    @patch("src.pubsub.subscriber_future")
    def test_shutdown_subscriber_success(self, mock_future, mock_environment_variables):
        """Test successfully shutting down subscriber."""
        mock_future.cancel = MagicMock()
        shutdown_subscriber()

        mock_future.cancel.assert_called_once()

    @patch("src.pubsub.subscriber_future", None)
    def test_shutdown_subscriber_no_future(self, mock_environment_variables):
        """Test shutting down when subscriber future is None."""
        # Should not raise error
        shutdown_subscriber()
        assert True


class TestCheckPubsubAccess:
    """Tests for check_pubsub_access function."""

    @patch("src.pubsub.subscriber")
    @patch("src.pubsub.SUBSCRIPTION_ID")
    def test_check_pubsub_access_connected(
        self, mock_sub_id, mock_subscriber, mock_environment_variables
    ):
        """Test checking Pub/Sub access when connected."""
        mock_sub_id = "test-subscription"
        mock_subscriber = MagicMock()

        with patch("src.pubsub.subscriber", mock_subscriber):
            with patch("src.pubsub.SUBSCRIPTION_ID", mock_sub_id):
                result = check_pubsub_access()

        assert result == "connected"

    @patch("src.pubsub.subscriber", None)
    @patch("src.pubsub.SUBSCRIPTION_ID", None)
    def test_check_pubsub_access_not_configured(self, mock_environment_variables):
        """Test checking Pub/Sub access when not configured."""
        result = check_pubsub_access()

        assert result == "not_configured"
