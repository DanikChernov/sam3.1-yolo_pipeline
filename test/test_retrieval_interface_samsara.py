"""
Tests for retrieval_interface_samsara module.
"""

import uuid

import pytest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, MagicMock
import requests

from src.retrieval_interface_samsara import (
    request_video,
    parse_iso_datetime,
    format_iso_datetime,
    request_media_metadata,
    find_matching_video,
    download_video,
    within_tolerance,
)


class TestParseISODatetime:
    """Tests for parse_iso_datetime function."""

    def test_parse_iso_datetime_with_z_suffix(self):
        """Test parsing ISO datetime with Z suffix."""
        dt_str = "2024-01-01T12:00:00Z"
        result = parse_iso_datetime(dt_str)
        assert isinstance(result, datetime)
        assert result.tzinfo is not None

    def test_parse_iso_datetime_with_timezone(self):
        """Test parsing ISO datetime with timezone offset."""
        dt_str = "2024-01-01T12:00:00+00:00"
        result = parse_iso_datetime(dt_str)
        assert isinstance(result, datetime)
        assert result.tzinfo is not None

    def test_parse_iso_datetime_with_microseconds(self):
        """Test parsing ISO datetime with microseconds."""
        dt_str = "2024-01-01T12:00:00.123456+00:00"
        result = parse_iso_datetime(dt_str)
        assert isinstance(result, datetime)
        assert result.microsecond == 123456

    def test_parse_iso_datetime_without_timezone(self):
        """Test parsing ISO datetime without timezone (assumes UTC)."""
        dt_str = "2024-01-01T12:00:00"
        result = parse_iso_datetime(dt_str)
        assert isinstance(result, datetime)
        assert result.tzinfo is not None  # Should default to UTC

    def test_parse_iso_datetime_invalid_format(self):
        """Test parsing invalid datetime format."""
        with pytest.raises(ValueError):
            parse_iso_datetime("invalid-date")

    def test_parse_iso_datetime_non_string(self):
        """Test parsing non-string input."""
        with pytest.raises(ValueError):
            parse_iso_datetime(12345)


class TestFormatISODatetime:
    """Tests for format_iso_datetime function."""

    def test_format_iso_datetime_utc(self):
        """Test formatting UTC datetime."""
        dt = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        result = format_iso_datetime(dt)
        assert result == "2024-01-01T12:00:00Z"

    def test_format_iso_datetime_naive(self):
        """Test formatting naive datetime (assumes UTC)."""
        dt = datetime(2024, 1, 1, 12, 0, 0)
        result = format_iso_datetime(dt)
        assert result.endswith("Z")

    def test_format_iso_datetime_with_timezone(self):
        """Test formatting datetime with timezone."""
        dt = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone(timedelta(hours=-5)))
        result = format_iso_datetime(dt)
        # Should convert to UTC
        assert result.endswith("Z")


class TestRequestVideo:
    """Tests for request_video function."""

    @patch("src.retrieval_interface_samsara.requests.post")
    @patch("src.retrieval_interface_samsara._get_cached_api_token", return_value="test-token")
    def test_request_video_success(self, mock_token, mock_post, mock_environment_variables):
        """Test successful video request."""
        mock_response_highres = MagicMock()
        mock_response_highres.status_code = 200
        mock_response_highres.json.return_value = {
            "data": {"retrievalId": "test-retrieval-id", "quotaStatus": "available"}
        }
        mock_response_lowres = MagicMock()
        mock_response_lowres.status_code = 200
        mock_response_lowres.json.return_value = {
            "data": {"retrievalId": "test-lowres-retrieval-id", "quotaStatus": "available"}
        }
        mock_post.side_effect = [mock_response_highres, mock_response_lowres]

        retrieval_id, lowres_retrieval_id, status_code, message = request_video(
            "vehicle123", "2024-01-01T12:00:00Z", "2024-01-01T12:01:00Z",
            business_id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
        )

        assert retrieval_id == "test-retrieval-id"
        assert lowres_retrieval_id == "test-lowres-retrieval-id"
        assert status_code == 200
        assert message == "available"
        assert mock_post.call_count == 2

    @patch("src.retrieval_interface_samsara.requests.post")
    @patch("src.retrieval_interface_samsara._get_cached_api_token", return_value="test-token")
    def test_request_video_error_status(self, mock_token, mock_post, mock_environment_variables):
        """Test video request with error status code."""
        mock_response_highres = MagicMock()
        mock_response_highres.status_code = 400
        mock_response_highres.json.return_value = {"message": "Bad request"}
        mock_response_lowres = MagicMock()
        mock_response_lowres.status_code = 400
        mock_response_lowres.json.return_value = {"message": "Bad request"}
        mock_post.side_effect = [mock_response_highres, mock_response_lowres]

        retrieval_id, lowres_retrieval_id, status_code, message = request_video(
            "vehicle123", "2024-01-01T12:00:00Z", "2024-01-01T12:01:00Z",
            business_id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
        )

        assert retrieval_id is None
        assert lowres_retrieval_id is None
        assert status_code == 400
        assert message == "Bad request"

    @patch("src.retrieval_interface_samsara.requests.post")
    @patch("src.retrieval_interface_samsara._get_cached_api_token", return_value="test-token")
    def test_request_video_request_exception(
        self, mock_token, mock_post, mock_environment_variables
    ):
        """Test video request with request exception."""
        mock_post.side_effect = requests.exceptions.RequestException("Connection error")

        retrieval_id, lowres_retrieval_id, status_code, message = request_video(
            "vehicle123", "2024-01-01T12:00:00Z", "2024-01-01T12:01:00Z",
            business_id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
        )

        assert retrieval_id is None
        assert lowres_retrieval_id is None
        assert status_code == 0
        assert "Connection error" in message

    def test_request_video_dry_run(self, mock_environment_variables):
        """Test video request in dry run mode."""
        retrieval_id, lowres_retrieval_id, status_code, message = request_video(
            "vehicle123", "2024-01-01T12:00:00Z", "2024-01-01T12:01:00Z",
            business_id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
            dry_run=True,
        )

        assert retrieval_id == "dry-run-mock-retrieval-id"
        assert lowres_retrieval_id == "dry-run-mock-lowres-retrieval-id"
        assert status_code == 200
        assert message == "dry-run"


class TestRequestMediaMetadata:
    """Tests for request_media_metadata function."""

    @patch("src.retrieval_interface_samsara.requests.get")
    def test_request_media_metadata_success(self, mock_get, mock_environment_variables):
        """Test successful media metadata request."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "data": {
                "media": [
                    {
                        "mediaType": "videoHighRes",
                        "startTime": "2024-01-01T12:00:00Z",
                        "endTime": "2024-01-01T12:01:00Z",
                    }
                ]
            }
        }
        mock_get.return_value = mock_response

        start_time = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end_time = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)

        result = request_media_metadata("vehicle123", start_time, end_time)

        assert result is not None
        assert len(result) == 1
        assert result[0]["mediaType"] == "videoHighRes"

    @patch("src.retrieval_interface_samsara.requests.get")
    def test_request_media_metadata_error_status(
        self, mock_get, mock_environment_variables
    ):
        """Test media metadata request with error status."""
        mock_response = MagicMock()
        mock_response.status_code = 500
        mock_response.text = "Internal server error"
        mock_get.return_value = mock_response

        start_time = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end_time = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)

        result = request_media_metadata("vehicle123", start_time, end_time)

        assert result is None

    @patch("src.retrieval_interface_samsara.requests.get")
    def test_request_media_metadata_no_data(self, mock_get, mock_environment_variables):
        """Test media metadata request with no data."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"data": {}}
        mock_get.return_value = mock_response

        start_time = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end_time = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)

        result = request_media_metadata("vehicle123", start_time, end_time)

        assert result is None


class TestWithinTolerance:
    """Tests for within_tolerance function."""

    def test_within_tolerance_true(self):
        """Test when candidate is within tolerance."""
        ref = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        candidate = datetime(
            2024, 1, 1, 12, 0, 1, tzinfo=timezone.utc
        )  # 1 second difference
        assert within_tolerance(candidate, ref) is True

    def test_within_tolerance_false(self):
        """Test when candidate is outside tolerance."""
        ref = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        candidate = datetime(
            2024, 1, 1, 12, 0, 5, tzinfo=timezone.utc
        )  # 5 seconds difference
        assert within_tolerance(candidate, ref) is False

    def test_within_tolerance_exact_match(self):
        """Test when candidate exactly matches reference."""
        ref = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        candidate = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        assert within_tolerance(candidate, ref) is True


class TestFindMatchingVideo:
    """Tests for find_matching_video function."""

    def test_find_matching_video_success(self):
        """Test finding a matching video."""
        media_items = [
            {
                "mediaType": "videoHighRes",
                "startTime": "2024-01-01T12:00:00Z",
                "endTime": "2024-01-01T12:01:00Z",
                "urlInfo": {"url": "https://example.com/video.mp4"},
                "availableAtTime": "2024-01-01T12:05:00Z",
            }
        ]
        start_ref = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end_ref = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)

        result = find_matching_video(media_items, start_ref, end_ref)

        assert result is not None
        assert result[0] == "https://example.com/video.mp4"
        assert result[1] == "2024-01-01T12:05:00Z"

    def test_find_matching_video_no_match(self):
        """Test when no matching video is found."""
        media_items = [
            {
                "mediaType": "videoHighRes",
                "startTime": "2024-01-01T12:10:00Z",  # Too far from reference
                "endTime": "2024-01-01T12:11:00Z",
                "urlInfo": {"url": "https://example.com/video.mp4"},
            }
        ]
        start_ref = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end_ref = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)

        result = find_matching_video(media_items, start_ref, end_ref)

        assert result is None

    def test_find_matching_video_wrong_media_type(self):
        """Test when media type doesn't match."""
        media_items = [
            {
                "mediaType": "image",  # Wrong type
                "startTime": "2024-01-01T12:00:00Z",
                "endTime": "2024-01-01T12:01:00Z",
                "urlInfo": {"url": "https://example.com/image.jpg"},
            }
        ]
        start_ref = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end_ref = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)

        result = find_matching_video(media_items, start_ref, end_ref)

        assert result is None


class TestDownloadVideo:
    """Tests for download_video function."""

    @patch("src.retrieval_interface_samsara.requests.get")
    @patch("builtins.open", create=True)
    def test_download_video_success(self, mock_open, mock_get, tmp_path):
        """Test successful video download."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.iter_content.return_value = [b"chunk1", b"chunk2"]
        mock_get.return_value = mock_response

        dest_path = tmp_path / "video.mp4"
        result = download_video("https://example.com/video.mp4", dest_path)

        assert result is True
        mock_get.assert_called_once()

    @patch("src.retrieval_interface_samsara.requests.get")
    def test_download_video_error_status(self, mock_get):
        """Test video download with error status."""
        mock_response = MagicMock()
        mock_response.status_code = 404
        mock_get.return_value = mock_response

        result = download_video("https://example.com/video.mp4", "dest.mp4")

        assert result is False

    @patch("src.retrieval_interface_samsara.requests.get")
    def test_download_video_request_exception(self, mock_get):
        """Test video download with request exception."""
        mock_get.side_effect = requests.exceptions.RequestException("Connection error")

        result = download_video("https://example.com/video.mp4", "dest.mp4")

        assert result is False
