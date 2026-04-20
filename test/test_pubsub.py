"""
Tests for pubsub module.
"""

import pytest
import json
import uuid
from datetime import datetime, timezone
from unittest.mock import patch, MagicMock

from src.pubsub import (
    process_message,
    callback,
    start_subscriber,
    shutdown_subscriber,
    check_pubsub_access,
    PermanentError,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _valid_msg_bytes(**overrides) -> bytes:
    data = {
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
    data.update(overrides)
    return json.dumps(data).encode("utf-8")


def _pubsub_message(data: bytes) -> MagicMock:
    msg = MagicMock()
    msg.message_id = "test-msg-id"
    msg.data = data
    msg.ack = MagicMock()
    msg.nack = MagicMock()
    return msg


def _make_closest_stop():
    return {
        "stop_id": 0,
        "start_time": 1000.0,
        "end_time": 1030.0,
        "avg_lat": 42.36,
        "avg_lon": -71.05,
        "distance_meters": 10.0,
        "duration_seconds": 30.0,
        "n_points": 10,
    }


# ---------------------------------------------------------------------------
# TestProcessMessage
# ---------------------------------------------------------------------------


class TestProcessMessage:
    """Tests for process_message function."""

    def test_process_message_raises_error_work_order_id_missing(self):
        """Test raising PermanentError when work_order_id is absent from message data."""
        with pytest.raises(PermanentError):
            process_message({"business_id": str(uuid.uuid4())})

    @patch("src.pubsub.check_video_artifact_exists", return_value=99)
    @patch("src.pubsub.CALIBRATION_MODE", False)
    def test_process_message_returns_when_artifact_exists(
        self, mock_check_exists, sample_work_order_event
    ):
        """Test returning without processing when a video artifact already exists in normal mode."""
        with patch("src.pubsub.create_video_artifact") as mock_create:
            process_message(sample_work_order_event)
            mock_create.assert_not_called()

    @patch("src.pubsub.check_video_artifact_exists", return_value=None)
    @patch("src.pubsub.create_video_artifact", return_value=42)
    @patch("src.pubsub.get_driver_locations", return_value=[])
    @patch("src.pubsub.set_video_artifact_status")
    @patch("src.pubsub.CALIBRATION_MODE", False)
    def test_process_message_failed_status_no_locations(
        self,
        mock_set_status,
        mock_get_locations,
        mock_create,
        mock_check_exists,
        sample_work_order_event,
    ):
        """Test setting video artifact status to failed when no driver locations are found."""
        process_message(sample_work_order_event)
        mock_set_status.assert_called_once_with(42, "failed")

    @patch("src.pubsub.check_video_artifact_exists", return_value=None)
    @patch("src.pubsub.create_video_artifact", return_value=7)
    @patch("src.pubsub.get_driver_locations", return_value=[])
    @patch("src.pubsub.set_video_artifact_status")
    @patch("src.pubsub.CALIBRATION_MODE", False)
    def test_process_message_returns_not_calibration_mode(
        self,
        mock_set_status,
        mock_get_locations,
        mock_create,
        mock_check_exists,
        sample_work_order_event,
    ):
        """Test returning early when message source contains 'calibration' but mode is not calibration."""
        sample_work_order_event["metadata"] = {"source": "calibration_run"}
        process_message(sample_work_order_event)
        mock_get_locations.assert_not_called()

    @patch("src.pubsub.check_video_artifact_exists", return_value=None)
    @patch("src.pubsub.create_video_artifact", return_value=1)
    @patch("src.pubsub.get_driver_locations")
    @patch("src.pubsub.CALIBRATION_MODE", False)
    def test_process_message_returns_timestamp_invalid(
        self,
        mock_get_locations,
        mock_create,
        mock_check_exists,
        sample_work_order_event,
    ):
        """Test returning early when timestamp is not a string or datetime object."""
        sample_work_order_event["timestamp"] = 12345
        process_message(sample_work_order_event)
        mock_get_locations.assert_not_called()

    @patch("src.pubsub.check_video_artifact_exists", return_value=None)
    @patch("src.pubsub.create_video_artifact", return_value=1)
    @patch("src.pubsub.get_driver_locations")
    @patch("src.pubsub.CALIBRATION_MODE", False)
    def test_process_message_converts_string_timestamp_successfully(
        self,
        mock_get_locations,
        mock_create,
        mock_check_exists,
        sample_work_order_event,
    ):
        """Test converting an ISO string timestamp to a datetime object successfully."""
        mock_get_locations.return_value = []
        with patch("src.pubsub.set_video_artifact_status"):
            process_message(sample_work_order_event)
        mock_get_locations.assert_called_once()

    @patch("src.pubsub.check_video_artifact_exists", return_value=None)
    @patch("src.pubsub.create_video_artifact", return_value=1)
    @patch("src.pubsub.get_driver_locations")
    @patch("src.pubsub.CALIBRATION_MODE", False)
    def test_process_message_accepts_datetime_timestamp(
        self,
        mock_get_locations,
        mock_create,
        mock_check_exists,
        sample_work_order_event,
    ):
        """Test accepting a datetime object directly as the message timestamp."""
        sample_work_order_event["timestamp"] = datetime.now(timezone.utc)
        mock_get_locations.return_value = []
        with patch("src.pubsub.set_video_artifact_status"):
            process_message(sample_work_order_event)
        mock_get_locations.assert_called_once()

    @patch("src.pubsub.check_video_artifact_exists", return_value=None)
    @patch("src.pubsub.create_video_artifact", return_value=1)
    @patch("src.pubsub.get_driver_locations")
    @patch("src.pubsub.CALIBRATION_MODE", False)
    def test_process_message_returns_business_id_missing(
        self,
        mock_get_locations,
        mock_create,
        mock_check_exists,
        sample_work_order_event,
    ):
        """Test returning early when business_id is absent from message data."""
        del sample_work_order_event["business_id"]
        process_message(sample_work_order_event)
        mock_get_locations.assert_not_called()

    @patch("src.pubsub.check_video_artifact_exists", return_value=None)
    @patch("src.pubsub.create_video_artifact", return_value=1)
    @patch("src.pubsub.get_driver_locations")
    @patch("src.pubsub.CALIBRATION_MODE", False)
    def test_process_message_returns_route_id_missing(
        self,
        mock_get_locations,
        mock_create,
        mock_check_exists,
        sample_work_order_event,
    ):
        """Test returning early when route_id is absent from message data."""
        del sample_work_order_event["route_id"]
        process_message(sample_work_order_event)
        mock_get_locations.assert_not_called()

    @patch("src.pubsub.check_video_artifact_exists", return_value=None)
    @patch("src.pubsub.create_video_artifact", return_value=1)
    @patch("src.pubsub.get_driver_locations")
    @patch("src.pubsub.CALIBRATION_MODE", False)
    def test_process_message_returns_service_date_missing(
        self,
        mock_get_locations,
        mock_create,
        mock_check_exists,
        sample_work_order_event,
    ):
        """Test returning early when service_date is absent from message data."""
        del sample_work_order_event["service_date"]
        process_message(sample_work_order_event)
        mock_get_locations.assert_not_called()

    @patch("src.pubsub.check_video_artifact_exists", return_value=None)
    @patch("src.pubsub.create_video_artifact", return_value=1)
    @patch("src.pubsub.get_driver_locations")
    @patch("src.pubsub.convert_locations_to_dataframe")
    @patch("src.pubsub.CALIBRATION_MODE", False)
    def test_process_message_returns_dataframe_is_empty(
        self,
        mock_convert,
        mock_get_locations,
        mock_create,
        mock_check_exists,
        sample_work_order_event,
    ):
        """Test returning early when converting locations produces an empty DataFrame."""
        import pandas as pd

        mock_get_locations.return_value = [{"geo_location": "test", "location_timestamp": 1}]
        mock_convert.return_value = pd.DataFrame()
        process_message(sample_work_order_event)

    @patch("src.pubsub.check_video_artifact_exists", return_value=None)
    @patch("src.pubsub.create_video_artifact", return_value=1)
    @patch("src.pubsub.get_driver_locations")
    @patch("src.pubsub.convert_locations_to_dataframe")
    @patch("src.pubsub.detect_stops_dbscan", return_value=None)
    @patch("src.pubsub.CALIBRATION_MODE", False)
    def test_process_message_returns_stops_returns_none(
        self,
        mock_detect,
        mock_convert,
        mock_get_locations,
        mock_create,
        mock_check_exists,
        sample_work_order_event,
        sample_trajectory_dataframe,
    ):
        """Test returning early when stop detection yields no stops."""
        mock_get_locations.return_value = [{"geo_location": "test", "location_timestamp": 1}]
        mock_convert.return_value = sample_trajectory_dataframe
        process_message(sample_work_order_event)

    @patch("src.pubsub.check_video_artifact_exists", return_value=None)
    @patch("src.pubsub.create_video_artifact", return_value=1)
    @patch("src.pubsub.get_driver_locations")
    @patch("src.pubsub.convert_locations_to_dataframe")
    @patch("src.pubsub.detect_stops_dbscan")
    @patch("src.pubsub.filter_short_stops", return_value=None)
    @patch("src.pubsub.CALIBRATION_MODE", False)
    def test_process_message_returns_filter_stops_returns_none(
        self,
        mock_filter,
        mock_detect,
        mock_convert,
        mock_get_locations,
        mock_create,
        mock_check_exists,
        sample_work_order_event,
        sample_trajectory_dataframe,
    ):
        """Test returning early when all stops are filtered out as too short."""
        mock_get_locations.return_value = [{"geo_location": "test", "location_timestamp": 1}]
        mock_convert.return_value = sample_trajectory_dataframe
        mock_detect.return_value = sample_trajectory_dataframe
        process_message(sample_work_order_event)

    @patch("src.pubsub.check_video_artifact_exists", return_value=None)
    @patch("src.pubsub.create_video_artifact", return_value=1)
    @patch("src.pubsub.get_driver_locations")
    @patch("src.pubsub.convert_locations_to_dataframe")
    @patch("src.pubsub.detect_stops_dbscan")
    @patch("src.pubsub.filter_short_stops")
    @patch("src.pubsub.merge_nearby_stops", return_value=None)
    @patch("src.pubsub.CALIBRATION_MODE", False)
    def test_process_message_returns_merge_stops_returns_none(
        self,
        mock_merge,
        mock_filter,
        mock_detect,
        mock_convert,
        mock_get_locations,
        mock_create,
        mock_check_exists,
        sample_work_order_event,
        sample_trajectory_dataframe,
    ):
        """Test returning early when all stops are eliminated after merging nearby stops."""
        mock_get_locations.return_value = [{"geo_location": "test", "location_timestamp": 1}]
        mock_convert.return_value = sample_trajectory_dataframe
        mock_detect.return_value = sample_trajectory_dataframe
        mock_filter.return_value = sample_trajectory_dataframe
        process_message(sample_work_order_event)

    @patch("src.pubsub.check_video_artifact_exists", return_value=None)
    @patch("src.pubsub.create_video_artifact", return_value=1)
    @patch("src.pubsub.get_driver_locations")
    @patch("src.pubsub.convert_locations_to_dataframe")
    @patch("src.pubsub.detect_stops_dbscan")
    @patch("src.pubsub.filter_short_stops")
    @patch("src.pubsub.merge_nearby_stops")
    @patch("src.pubsub.generate_stop_summary")
    @patch("src.pubsub.CALIBRATION_MODE", False)
    def test_process_message_returns_lat_lon_missing(
        self,
        mock_summary,
        mock_merge,
        mock_filter,
        mock_detect,
        mock_convert,
        mock_get_locations,
        mock_create,
        mock_check_exists,
        sample_work_order_event,
        sample_trajectory_dataframe,
    ):
        """Test returning early when location coordinates are missing from message data."""
        del sample_work_order_event["location_lat"]
        mock_get_locations.return_value = [{"geo_location": "test", "location_timestamp": 1}]
        mock_convert.return_value = sample_trajectory_dataframe
        mock_detect.return_value = sample_trajectory_dataframe
        mock_filter.return_value = sample_trajectory_dataframe
        mock_merge.return_value = sample_trajectory_dataframe
        mock_summary.return_value = sample_trajectory_dataframe
        process_message(sample_work_order_event)

    @patch("src.pubsub.check_video_artifact_exists", return_value=None)
    @patch("src.pubsub.create_video_artifact", return_value=1)
    @patch("src.pubsub.get_driver_locations")
    @patch("src.pubsub.convert_locations_to_dataframe")
    @patch("src.pubsub.detect_stops_dbscan")
    @patch("src.pubsub.filter_short_stops")
    @patch("src.pubsub.merge_nearby_stops")
    @patch("src.pubsub.generate_stop_summary")
    @patch("src.pubsub.find_closest_stop_to_work_order", return_value=None)
    @patch("src.pubsub.CALIBRATION_MODE", False)
    def test_process_message_returns_no_closest_stop_found(
        self,
        mock_find,
        mock_summary,
        mock_merge,
        mock_filter,
        mock_detect,
        mock_convert,
        mock_get_locations,
        mock_create,
        mock_check_exists,
        sample_work_order_event,
        sample_trajectory_dataframe,
    ):
        """Test returning early when no stop can be matched to the work order location."""
        mock_get_locations.return_value = [{"geo_location": "test", "location_timestamp": 1}]
        mock_convert.return_value = sample_trajectory_dataframe
        mock_detect.return_value = sample_trajectory_dataframe
        mock_filter.return_value = sample_trajectory_dataframe
        mock_merge.return_value = sample_trajectory_dataframe
        mock_summary.return_value = sample_trajectory_dataframe
        process_message(sample_work_order_event)

    @patch("src.pubsub.check_video_artifact_exists", return_value=None)
    @patch("src.pubsub.create_video_artifact", return_value=5)
    @patch("src.pubsub.get_driver_locations")
    @patch("src.pubsub.convert_locations_to_dataframe")
    @patch("src.pubsub.detect_stops_dbscan")
    @patch("src.pubsub.filter_short_stops")
    @patch("src.pubsub.merge_nearby_stops")
    @patch("src.pubsub.generate_stop_summary")
    @patch("src.pubsub.find_closest_stop_to_work_order")
    @patch("src.pubsub.request_video")
    @patch("src.pubsub.update_video_artifact_metadata")
    @patch("src.pubsub.CALIBRATION_MODE", False)
    def test_process_message_updates_metadata_successful_request(
        self,
        mock_update,
        mock_request_video,
        mock_find,
        mock_summary,
        mock_merge,
        mock_filter,
        mock_detect,
        mock_convert,
        mock_get_locations,
        mock_create,
        mock_check_exists,
        sample_work_order_event,
        sample_trajectory_dataframe,
    ):
        """Test updating video artifact metadata with pending status when video request succeeds."""
        mock_get_locations.return_value = [{"geo_location": "test", "location_timestamp": 1}]
        mock_convert.return_value = sample_trajectory_dataframe
        mock_detect.return_value = sample_trajectory_dataframe
        mock_filter.return_value = sample_trajectory_dataframe
        mock_merge.return_value = sample_trajectory_dataframe
        mock_summary.return_value = sample_trajectory_dataframe
        mock_find.return_value = _make_closest_stop()
        mock_request_video.return_value = ("retrieval-id-123", None, 201, None)

        process_message(sample_work_order_event)

        mock_request_video.assert_called_once()
        mock_update.assert_called_once()
        _, kwargs = mock_update.call_args
        assert kwargs["status"] == "pending"
        assert "retrieval_id" in kwargs["metadata_json"]

    @patch("src.pubsub.check_video_artifact_exists", return_value=None)
    @patch("src.pubsub.create_video_artifact", return_value=5)
    @patch("src.pubsub.get_driver_locations")
    @patch("src.pubsub.convert_locations_to_dataframe")
    @patch("src.pubsub.detect_stops_dbscan")
    @patch("src.pubsub.filter_short_stops")
    @patch("src.pubsub.merge_nearby_stops")
    @patch("src.pubsub.generate_stop_summary")
    @patch("src.pubsub.find_closest_stop_to_work_order")
    @patch("src.pubsub.request_video")
    @patch("src.pubsub.update_video_artifact_metadata")
    @patch("src.pubsub.CALIBRATION_MODE", False)
    def test_process_message_lowres_retrieval_id_in_metadata(
        self,
        mock_update,
        mock_request_video,
        mock_find,
        mock_summary,
        mock_merge,
        mock_filter,
        mock_detect,
        mock_convert,
        mock_get_locations,
        mock_create,
        mock_check_exists,
        sample_work_order_event,
        sample_trajectory_dataframe,
    ):
        """Test including lowres_retrieval_id in metadata when the low-res request also succeeds."""
        mock_get_locations.return_value = [{"geo_location": "test", "location_timestamp": 1}]
        mock_convert.return_value = sample_trajectory_dataframe
        mock_detect.return_value = sample_trajectory_dataframe
        mock_filter.return_value = sample_trajectory_dataframe
        mock_merge.return_value = sample_trajectory_dataframe
        mock_summary.return_value = sample_trajectory_dataframe
        mock_find.return_value = _make_closest_stop()
        mock_request_video.return_value = ("retrieval-id-hi", "retrieval-id-lo", 201, None)

        process_message(sample_work_order_event)

        _, kwargs = mock_update.call_args
        assert kwargs["metadata_json"]["lowres_retrieval_id"] == "retrieval-id-lo"

    @patch("src.pubsub.check_video_artifact_exists", return_value=None)
    @patch("src.pubsub.create_video_artifact", return_value=5)
    @patch("src.pubsub.get_driver_locations")
    @patch("src.pubsub.convert_locations_to_dataframe")
    @patch("src.pubsub.detect_stops_dbscan")
    @patch("src.pubsub.filter_short_stops")
    @patch("src.pubsub.merge_nearby_stops")
    @patch("src.pubsub.generate_stop_summary")
    @patch("src.pubsub.find_closest_stop_to_work_order")
    @patch("src.pubsub.request_video")
    @patch("src.pubsub.update_video_artifact_metadata")
    @patch("src.pubsub.CALIBRATION_MODE", False)
    def test_process_message_updates_metadata_with_failed_status(
        self,
        mock_update,
        mock_request_video,
        mock_find,
        mock_summary,
        mock_merge,
        mock_filter,
        mock_detect,
        mock_convert,
        mock_get_locations,
        mock_create,
        mock_check_exists,
        sample_work_order_event,
        sample_trajectory_dataframe,
    ):
        """Test updating metadata with failed status when both retrieval IDs are None."""
        mock_get_locations.return_value = [{"geo_location": "test", "location_timestamp": 1}]
        mock_convert.return_value = sample_trajectory_dataframe
        mock_detect.return_value = sample_trajectory_dataframe
        mock_filter.return_value = sample_trajectory_dataframe
        mock_merge.return_value = sample_trajectory_dataframe
        mock_summary.return_value = sample_trajectory_dataframe
        mock_find.return_value = _make_closest_stop()
        mock_request_video.return_value = (None, None, 500, "Internal error")

        process_message(sample_work_order_event)

        _, kwargs = mock_update.call_args
        assert kwargs["status"] == "failed"
        assert "Internal error" in kwargs["error_message"]

    @patch("src.pubsub.check_video_artifact_exists", return_value=None)
    @patch("src.pubsub.create_video_artifact", return_value=1)
    @patch("src.pubsub.get_driver_locations")
    @patch("src.pubsub.convert_locations_to_dataframe")
    @patch("src.pubsub.detect_stops_dbscan")
    @patch("src.pubsub.CALIBRATION_MODE", False)
    def test_process_message_reraises_permanent_error(
        self,
        mock_detect,
        mock_convert,
        mock_get_locations,
        mock_create,
        mock_check_exists,
        sample_work_order_event,
        sample_trajectory_dataframe,
    ):
        """Test re-raising PermanentError so the callback can acknowledge the message."""
        mock_get_locations.return_value = [{"geo_location": "test", "location_timestamp": 1}]
        mock_convert.return_value = sample_trajectory_dataframe
        mock_detect.side_effect = PermanentError("fatal")

        with pytest.raises(PermanentError):
            process_message(sample_work_order_event)

    @patch("src.pubsub.check_video_artifact_exists", return_value=None)
    @patch("src.pubsub.create_video_artifact", return_value=1)
    @patch("src.pubsub.get_driver_locations")
    @patch("src.pubsub.convert_locations_to_dataframe")
    @patch("src.pubsub.detect_stops_dbscan")
    @patch("src.pubsub.CALIBRATION_MODE", False)
    def test_process_message_reraises_general_exception(
        self,
        mock_detect,
        mock_convert,
        mock_get_locations,
        mock_create,
        mock_check_exists,
        sample_work_order_event,
        sample_trajectory_dataframe,
    ):
        """Test re-raising unexpected exceptions so the callback can nack the message."""
        mock_get_locations.return_value = [{"geo_location": "test", "location_timestamp": 1}]
        mock_convert.return_value = sample_trajectory_dataframe
        mock_detect.side_effect = RuntimeError("unexpected")

        with pytest.raises(RuntimeError):
            process_message(sample_work_order_event)

    @patch("src.pubsub.check_video_artifact_exists", return_value=None)
    @patch("src.pubsub.create_video_artifact", return_value=10)
    @patch("src.pubsub.get_driver_locations")
    @patch("src.pubsub.convert_locations_to_dataframe")
    @patch("src.pubsub.detect_stops_dbscan")
    @patch("src.pubsub.filter_short_stops")
    @patch("src.pubsub.merge_nearby_stops")
    @patch("src.pubsub.generate_stop_summary")
    @patch("src.pubsub.find_closest_stop_to_work_order")
    @patch("src.pubsub.request_video")
    @patch("src.pubsub.update_video_artifact_metadata")
    @patch("src.pubsub.CALIBRATION_MODE", True)
    @patch("src.pubsub.VEHICLE_ID_LIST", ["vehicle-1", "vehicle-2"])
    def test_process_message_creates_artifact_per_vehicle_in_calibration_mode(
        self,
        mock_update,
        mock_request_video,
        mock_find,
        mock_summary,
        mock_merge,
        mock_filter,
        mock_detect,
        mock_convert,
        mock_get_locations,
        mock_create,
        mock_check_exists,
        sample_work_order_event,
        sample_trajectory_dataframe,
    ):
        """Test creating a separate video artifact per vehicle ID when in calibration mode."""
        mock_get_locations.return_value = [{"geo_location": "test", "location_timestamp": 1}]
        mock_convert.return_value = sample_trajectory_dataframe
        mock_detect.return_value = sample_trajectory_dataframe
        mock_filter.return_value = sample_trajectory_dataframe
        mock_merge.return_value = sample_trajectory_dataframe
        mock_summary.return_value = sample_trajectory_dataframe
        mock_find.return_value = _make_closest_stop()
        mock_request_video.return_value = ("rid", None, 201, None)

        process_message(sample_work_order_event)

        assert mock_create.call_count == 2
        assert mock_request_video.call_count == 2


# ---------------------------------------------------------------------------
# TestCallback
# ---------------------------------------------------------------------------


class TestCallback:
    """Tests for callback function."""

    @patch("src.pubsub.process_message")
    def test_callback_acknowledges_message_on_success(
        self, mock_process
    ):
        """Test acknowledging the message after successful processing."""
        msg = _pubsub_message(_valid_msg_bytes())
        callback(msg)
        mock_process.assert_called_once()
        msg.ack.assert_called_once()

    def test_callback_acknowledges_message_on_invalid_json(self):
        """Test acknowledging the message when the payload is not valid JSON."""
        msg = _pubsub_message(b"not json {{")
        callback(msg)
        msg.ack.assert_called_once()

    def test_callback_acknowledges_message_on_validation_error(self):
        """Test acknowledging the message when the payload fails Pydantic validation."""
        data = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "invalid_field": "missing_required_fields",
        }
        msg = _pubsub_message(json.dumps(data).encode())
        callback(msg)
        msg.ack.assert_called_once()

    @patch("src.pubsub.process_message")
    def test_callback_converts_string_timestamp(self, mock_process):
        """Test converting a string timestamp returned by Pydantic's dict() back to a datetime object."""
        with patch("src.pubsub.WorkOrderEvent") as MockEvent:
            instance = MagicMock()
            instance.dict.return_value = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "work_order_id": str(uuid.uuid4()),
            }
            MockEvent.return_value = instance
            msg = _pubsub_message(_valid_msg_bytes())
            callback(msg)
        mock_process.assert_called_once()
        call_args = mock_process.call_args[0][0]
        assert isinstance(call_args["timestamp"], datetime)

    def test_callback_acknowledges_message_on_value_error(self):
        """Test acknowledging the message when the timestamp string cannot be parsed."""
        data = {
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
            "timestamp": "not-a-valid-timestamp",
        }
        msg = _pubsub_message(json.dumps(data).encode())
        callback(msg)
        msg.ack.assert_called_once()

    @patch("src.pubsub.process_message", side_effect=PermanentError("fatal"))
    def test_callback_acknowledges_message_on_permanent_error(self, mock_process):
        """Test acknowledging the message when a PermanentError is raised during processing."""
        msg = _pubsub_message(_valid_msg_bytes())
        callback(msg)
        msg.ack.assert_called_once()

    @patch("src.pubsub.process_message", side_effect=RuntimeError("boom"))
    def test_callback_nacks_message_on_unexpected_exception(self, mock_process):
        """Test nacking the message when an unexpected exception occurs during processing."""
        msg = _pubsub_message(_valid_msg_bytes())
        callback(msg)
        msg.nack.assert_called_once()


# ---------------------------------------------------------------------------
# TestStartSubscriber
# ---------------------------------------------------------------------------


class TestStartSubscriber:
    """Tests for start_subscriber function."""

    @patch("src.pubsub.SUBSCRIPTION_ID", None)
    def test_start_subscriber_returns_subscription_id_missing(self):
        """Test returning without creating a subscriber when SUBSCRIPTION_ID is not configured."""
        import src.pubsub as m
        start_subscriber()
        assert m.subscriber is None

    @patch("src.pubsub.PROJECT_ID", "test-project")
    @patch("src.pubsub.SUBSCRIPTION_ID", "test-subscription")
    @patch("src.pubsub.pubsub_v1.SubscriberClient", side_effect=Exception("init failed"))
    def test_start_subscriber_handles_init_exception(self, mock_client):
        """Test handling an exception raised during SubscriberClient initialization."""
        import src.pubsub as m
        start_subscriber()
        assert m.subscriber is None
        assert m.subscriber_future is None

    @patch("src.pubsub.PROJECT_ID", "test-project")
    @patch("src.pubsub.SUBSCRIPTION_ID", "test-subscription")
    @patch("src.pubsub.pubsub_v1.SubscriberClient")
    def test_start_subscriber_cancels_on_timeout_error(self, mock_client_class):
        """Test cancelling the subscriber future when result() raises TimeoutError."""
        mock_client = MagicMock()
        mock_future = MagicMock()
        mock_future.result.side_effect = [TimeoutError(), None]
        mock_client.subscribe.return_value = mock_future
        mock_client_class.return_value = mock_client

        start_subscriber()

        mock_future.cancel.assert_called_once()

    @patch("src.pubsub.PROJECT_ID", "test-project")
    @patch("src.pubsub.SUBSCRIPTION_ID", "test-subscription")
    @patch("src.pubsub.pubsub_v1.SubscriberClient")
    def test_start_subscriber_logs_cancelled(self, mock_client_class):
        """Test logging a cancellation notice when the subscriber future was already cancelled."""
        mock_client = MagicMock()
        mock_future = MagicMock()
        mock_future.result.side_effect = Exception("cancelled")
        mock_future.cancelled.return_value = True
        mock_client.subscribe.return_value = mock_future
        mock_client_class.return_value = mock_client

        start_subscriber()

        mock_future.cancel.assert_not_called()

    @patch("src.pubsub.PROJECT_ID", "test-project")
    @patch("src.pubsub.SUBSCRIPTION_ID", "test-subscription")
    @patch("src.pubsub.pubsub_v1.SubscriberClient")
    def test_start_subscriber_on_unexpected_exception(
        self, mock_client_class
    ):
        """Test cancelling the future and logging an error when an unexpected exception occurs."""
        mock_client = MagicMock()
        mock_future = MagicMock()
        mock_future.result.side_effect = Exception("network failure")
        mock_future.cancelled.return_value = False
        mock_client.subscribe.return_value = mock_future
        mock_client_class.return_value = mock_client

        start_subscriber()

        mock_future.cancel.assert_called_once()


# ---------------------------------------------------------------------------
# TestShutdownSubscriber
# ---------------------------------------------------------------------------


class TestShutdownSubscriber:
    """Tests for shutdown_subscriber function."""

    def test_shutdown_subscriber_successfully(self):
        """Test cancelling the subscriber future when it exists."""
        mock_future = MagicMock()
        with patch("src.pubsub.subscriber_future", mock_future):
            shutdown_subscriber()
        mock_future.cancel.assert_called_once()

    def test_shutdown_subscriber_future_is_none(self):
        """Test that no error is raised when the subscriber future is None."""
        with patch("src.pubsub.subscriber_future", None):
            shutdown_subscriber()


# ---------------------------------------------------------------------------
# TestCheckPubsubAccess
# ---------------------------------------------------------------------------


class TestCheckPubsubAccess:
    """Tests for check_pubsub_access function."""

    def test_check_pubsub_access_returns_connected(self):
        """Test returning 'connected' when both SUBSCRIPTION_ID and subscriber are set."""
        with patch("src.pubsub.SUBSCRIPTION_ID", "projects/p/subscriptions/s"):
            with patch("src.pubsub.subscriber", MagicMock()):
                result = check_pubsub_access()
        assert result == "connected"

    def test_check_pubsub_access_subscription_id_missing(self):
        """Test returning 'not_configured' when SUBSCRIPTION_ID is None."""
        with patch("src.pubsub.SUBSCRIPTION_ID", None):
            with patch("src.pubsub.subscriber", MagicMock()):
                result = check_pubsub_access()
        assert result == "not_configured"

    def test_check_pubsub_access_subscriber_missing(self):
        """Test returning 'not_configured' when subscriber has not been initialized."""
        with patch("src.pubsub.SUBSCRIPTION_ID", "projects/p/subscriptions/s"):
            with patch("src.pubsub.subscriber", None):
                result = check_pubsub_access()
        assert result == "not_configured"
