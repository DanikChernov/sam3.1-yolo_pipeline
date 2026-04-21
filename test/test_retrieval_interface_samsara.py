"""
Tests for retrieval_interface_samsara module.
"""

import uuid

import pytest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, MagicMock
import requests

from src.retrieval_interface_samsara import (
    _resolve_business_name,
    get_api_token,
    _get_cached_api_token,
    get_fleet_vehicles,
    parse_datetime,
    datetime_to_iso_utc,
    request_video,
    parse_iso_datetime,
    format_iso_datetime,
    request_media_metadata,
    find_matching_video,
    get_retrieval_media,
    download_video,
    within_tolerance,
    _API_TOKEN_CACHE,
)

TEST_BUSINESS_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")


@pytest.fixture(autouse=True)
def clear_token_cache():
    """Clear the module-level API token cache before and after each test."""
    _API_TOKEN_CACHE.clear()
    yield
    _API_TOKEN_CACHE.clear()


class TestResolveBusinessName:
    """Tests for _resolve_business_name function."""

    @patch("src.retrieval_interface_samsara.get_business_name", return_value="acme")
    def test_resolve_business_name_successfully(self, mock_get):
        """Test returning the business name when the database lookup succeeds."""
        result = _resolve_business_name(TEST_BUSINESS_ID)
        assert result == "acme"
        mock_get.assert_called_once_with(TEST_BUSINESS_ID)

    @patch("src.retrieval_interface_samsara.get_business_name", return_value=None)
    def test_resolve_business_name_name_not_found(self, mock_get):
        """Test raising ValueError when the business name cannot be resolved from the database."""
        with pytest.raises(ValueError, match="Could not resolve business_name"):
            _resolve_business_name(TEST_BUSINESS_ID)


class TestGetApiToken:
    """Tests for get_api_token function."""

    @patch("src.retrieval_interface_samsara.secretmanager.SecretManagerServiceClient")
    def test_get_api_token_successfully(self, mock_client_class):
        """Test returning the API token from Secret Manager successfully."""
        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.payload.data = b"my-secret-token"
        mock_client.access_secret_version.return_value = mock_response
        mock_client_class.return_value = mock_client

        result = get_api_token("acme")

        assert result == "my-secret-token"
        mock_client.access_secret_version.assert_called_once()

    @patch("src.retrieval_interface_samsara.secretmanager.SecretManagerServiceClient")
    def test_get_api_token_secret_manager_fails(self, mock_client_class):
        """Test re-raising the exception when Secret Manager access fails."""
        mock_client = MagicMock()
        mock_client.access_secret_version.side_effect = Exception("permission denied")
        mock_client_class.return_value = mock_client

        with pytest.raises(Exception, match="permission denied"):
            get_api_token("acme")


class TestGetCachedApiToken:
    """Tests for _get_cached_api_token function."""

    @patch("src.retrieval_interface_samsara._resolve_business_name", return_value="acme")
    @patch("src.retrieval_interface_samsara.get_api_token", return_value="fresh-token")
    def test_get_cached_api_token_fetches_and_caches_token(
        self, mock_get_token, mock_resolve
    ):
        """Test fetching the token from Secret Manager and storing it in the cache on first call."""
        result = _get_cached_api_token(TEST_BUSINESS_ID)
        assert result == "fresh-token"
        assert _API_TOKEN_CACHE[str(TEST_BUSINESS_ID)] == "fresh-token"
        mock_get_token.assert_called_once_with("acme")

    @patch("src.retrieval_interface_samsara._resolve_business_name", return_value="acme")
    @patch("src.retrieval_interface_samsara.get_api_token", return_value="fresh-token")
    def test_get_cached_api_token_returns_cached_token(
        self, mock_get_token, mock_resolve
    ):
        """Test returning the cached token without calling Secret Manager again on subsequent calls."""
        _API_TOKEN_CACHE[str(TEST_BUSINESS_ID)] = "cached-token"
        result = _get_cached_api_token(TEST_BUSINESS_ID)
        assert result == "cached-token"
        mock_get_token.assert_not_called()


class TestGetFleetVehicles:
    """Tests for get_fleet_vehicles function."""

    @patch("src.retrieval_interface_samsara._get_cached_api_token", return_value="tok")
    @patch("src.retrieval_interface_samsara.requests.get")
    def test_get_fleet_vehicles_returns_all_vehicles(
        self, mock_get, mock_token
    ):
        """Test returning all vehicles when the response has no next page."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "data": [{"id": "v1", "name": "Truck 1"}],
            "pagination": {"hasNextPage": False},
        }
        mock_get.return_value = mock_response

        result = get_fleet_vehicles(TEST_BUSINESS_ID)

        assert len(result) == 1
        assert result[0]["id"] == "v1"
        assert mock_get.call_count == 1

    @patch("src.retrieval_interface_samsara._get_cached_api_token", return_value="tok")
    @patch("src.retrieval_interface_samsara.requests.get")
    def test_get_fleet_vehicles_follows_pagination_cursor(
        self, mock_get, mock_token
    ):
        """Test following pagination cursors until all vehicle pages are retrieved."""
        page1 = MagicMock()
        page1.status_code = 200
        page1.json.return_value = {
            "data": [{"id": "v1"}],
            "pagination": {"hasNextPage": True, "endCursor": "cursor-abc"},
        }
        page2 = MagicMock()
        page2.status_code = 200
        page2.json.return_value = {
            "data": [{"id": "v2"}],
            "pagination": {"hasNextPage": False},
        }
        mock_get.side_effect = [page1, page2]

        result = get_fleet_vehicles(TEST_BUSINESS_ID)

        assert len(result) == 2
        assert mock_get.call_count == 2
        _, kwargs = mock_get.call_args_list[1]
        assert kwargs["params"]["after"] == "cursor-abc"

    @patch("src.retrieval_interface_samsara._get_cached_api_token", return_value="tok")
    @patch("src.retrieval_interface_samsara.requests.get")
    def test_get_fleet_vehicles_api_error(
        self, mock_get, mock_token
    ):
        """Test returning whatever vehicles were collected before the API returned an error."""
        mock_response = MagicMock()
        mock_response.status_code = 500
        mock_response.text = "server error"
        mock_get.return_value = mock_response

        result = get_fleet_vehicles(TEST_BUSINESS_ID)

        assert result == []


class TestParseDatetime:
    """Tests for parse_datetime function."""

    def test_parse_datetime_parses_csv_format_successfully(self):
        """Test parsing a datetime string in the CSV format used by Samsara exports."""
        result = parse_datetime("2025-11-14 12:18:14.000")
        assert isinstance(result, datetime)
        assert result.year == 2025
        assert result.month == 11
        assert result.day == 14
        assert result.hour == 12


class TestDatetimeToIsoUtc:
    """Tests for datetime_to_iso_utc function."""

    def test_datetime_to_iso_utc_formats_naive_datetime(self):
        """Test formatting a naive datetime as a UTC ISO string with second precision."""
        dt = datetime(2024, 1, 1, 12, 0, 0, 500000)
        result = datetime_to_iso_utc(dt)
        assert result == "2024-01-01T12:00:01Z"

    def test_datetime_to_iso_utc_converts_aware_datetime_to_utc(self):
        """Test converting a timezone-aware datetime to a UTC ISO string."""
        dt = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone(timedelta(hours=5)))
        result = datetime_to_iso_utc(dt)
        assert result == "2024-01-01T07:00:00Z"

    def test_datetime_to_iso_utc_rounds_half_second_up(self):
        """Test rounding up when the microseconds are at or above 500000."""
        dt = datetime(2024, 1, 1, 12, 0, 0, 600000)
        result = datetime_to_iso_utc(dt)
        assert result == "2024-01-01T12:00:01Z"


class TestParseISODatetime:
    """Tests for parse_iso_datetime function."""

    def test_parse_iso_datetime_with_z_suffix(self):
        """Test parsing ISO datetime with Z suffix."""
        result = parse_iso_datetime("2024-01-01T12:00:00Z")
        assert isinstance(result, datetime)
        assert result.tzinfo is not None

    def test_parse_iso_datetime_with_timezone_offset(self):
        """Test parsing ISO datetime with explicit timezone offset."""
        result = parse_iso_datetime("2024-01-01T12:00:00+00:00")
        assert isinstance(result, datetime)
        assert result.tzinfo is not None

    def test_parse_iso_datetime_with_microseconds(self):
        """Test parsing ISO datetime with microsecond precision."""
        result = parse_iso_datetime("2024-01-01T12:00:00.123456+00:00")
        assert isinstance(result, datetime)
        assert result.microsecond == 123456

    def test_parse_iso_datetime_without_timezone(self):
        """Test parsing an ISO datetime string without timezone and defaulting to UTC."""
        result = parse_iso_datetime("2024-01-01T12:00:00")
        assert isinstance(result, datetime)
        assert result.tzinfo is not None

    def test_parse_iso_datetime_invalid_format(self):
        """Test raising ValueError when the string cannot be parsed as a datetime."""
        with pytest.raises(ValueError):
            parse_iso_datetime("invalid-date")

    def test_parse_iso_datetime_non_string(self):
        """Test raising ValueError when the input is not a string."""
        with pytest.raises(ValueError):
            parse_iso_datetime(12345)


class TestFormatISODatetime:
    """Tests for format_iso_datetime function."""

    def test_format_iso_datetime_utc_aware_datetime(self):
        """Test formatting a UTC-aware datetime to an ISO string ending with Z."""
        dt = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        assert format_iso_datetime(dt) == "2024-01-01T12:00:00Z"

    def test_format_iso_datetime_naive_datetime(self):
        """Test formatting a naive datetime by treating it as UTC."""
        dt = datetime(2024, 1, 1, 12, 0, 0)
        assert format_iso_datetime(dt).endswith("Z")

    def test_format_iso_datetime_converts_non_utc_timezone(self):
        """Test converting a non-UTC timezone-aware datetime to UTC before formatting."""
        dt = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone(timedelta(hours=-5)))
        assert format_iso_datetime(dt).endswith("Z")


class TestRequestVideo:
    """Tests for request_video function."""

    @patch("src.retrieval_interface_samsara.time.sleep")
    @patch("src.retrieval_interface_samsara.requests.post")
    @patch("src.retrieval_interface_samsara._get_cached_api_token", return_value="tok")
    def test_request_video_retrieval_ids_on_success(
        self, mock_token, mock_post, mock_sleep
    ):
        """Test returning both high-res and low-res retrieval IDs when both requests succeed."""
        hi = MagicMock()
        hi.status_code = 200
        hi.json.return_value = {"data": {"retrievalId": "hi-id", "quotaStatus": "available"}}
        lo = MagicMock()
        lo.status_code = 200
        lo.json.return_value = {"data": {"retrievalId": "lo-id", "quotaStatus": "available"}}
        mock_post.side_effect = [hi, lo]

        rid, lowres_rid, status, msg = request_video(
            "v1", "2024-01-01T12:00:00Z", "2024-01-01T12:01:00Z",
            business_id=TEST_BUSINESS_ID,
        )

        assert rid == "hi-id"
        assert lowres_rid == "lo-id"
        assert status == 200
        assert msg == "available"
        assert mock_post.call_count == 2

    @patch("src.retrieval_interface_samsara.time.sleep")
    @patch("src.retrieval_interface_samsara.requests.post")
    @patch("src.retrieval_interface_samsara._get_cached_api_token", return_value="tok")
    def test_request_video_retrieval_ids_on_api_error(
        self, mock_token, mock_post, mock_sleep
    ):
        """Test returning None retrieval IDs and error details when both requests fail."""
        hi = MagicMock()
        hi.status_code = 400
        hi.json.return_value = {"message": "Bad request"}
        lo = MagicMock()
        lo.status_code = 400
        lo.json.return_value = {"message": "Bad request"}
        mock_post.side_effect = [hi, lo]

        rid, lowres_rid, status, msg = request_video(
            "v1", "2024-01-01T12:00:00Z", "2024-01-01T12:01:00Z",
            business_id=TEST_BUSINESS_ID,
        )

        assert rid is None
        assert lowres_rid is None
        assert status == 400
        assert msg == "Bad request"

    @patch("src.retrieval_interface_samsara.time.sleep")
    @patch("src.retrieval_interface_samsara.requests.post")
    @patch("src.retrieval_interface_samsara._get_cached_api_token", return_value="tok")
    def test_request_video_request_exception(
        self, mock_token, mock_post, mock_sleep
    ):
        """Test returning status code 0 and error text when a network exception occurs."""
        mock_post.side_effect = requests.exceptions.RequestException("Connection error")

        rid, lowres_rid, status, msg = request_video(
            "v1", "2024-01-01T12:00:00Z", "2024-01-01T12:01:00Z",
            business_id=TEST_BUSINESS_ID,
        )

        assert rid is None
        assert lowres_rid is None
        assert status == 0
        assert "Connection error" in msg

    def test_request_video_dry_run_mode(self):
        """Test returning fixed mock retrieval IDs without making API calls when dry_run is True."""
        rid, lowres_rid, status, msg = request_video(
            "v1", "2024-01-01T12:00:00Z", "2024-01-01T12:01:00Z",
            business_id=TEST_BUSINESS_ID,
            dry_run=True,
        )

        assert rid == "dry-run-mock-retrieval-id"
        assert lowres_rid == "dry-run-mock-lowres-retrieval-id"
        assert status == 200
        assert msg == "dry-run"


class TestRequestMediaMetadata:
    """Tests for request_media_metadata function."""

    @patch("src.retrieval_interface_samsara._get_cached_api_token", return_value="tok")
    @patch("src.retrieval_interface_samsara.requests.get")
    def test_request_media_metadata_success(
        self, mock_get, mock_token
    ):
        """Test returning the media list when the API responds with valid data."""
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

        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)
        result = request_media_metadata("v1", start, end, TEST_BUSINESS_ID)

        assert result is not None
        assert len(result) == 1
        assert result[0]["mediaType"] == "videoHighRes"

    @patch("src.retrieval_interface_samsara._get_cached_api_token", return_value="tok")
    @patch("src.retrieval_interface_samsara.requests.get")
    def test_request_media_metadata_none_on_error_status(
        self, mock_get, mock_token
    ):
        """Test returning None when the API returns a non-200 status code."""
        mock_response = MagicMock()
        mock_response.status_code = 500
        mock_response.text = "Internal server error"
        mock_get.return_value = mock_response

        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)
        result = request_media_metadata("v1", start, end, TEST_BUSINESS_ID)

        assert result is None

    @patch("src.retrieval_interface_samsara._get_cached_api_token", return_value="tok")
    @patch("src.retrieval_interface_samsara.requests.get")
    def test_request_media_metadata_data_field_empty(
        self, mock_get, mock_token
    ):
        """Test returning None when the response data field is empty."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"data": {}}
        mock_get.return_value = mock_response

        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)
        result = request_media_metadata("v1", start, end, TEST_BUSINESS_ID)

        assert result is None

    @patch("src.retrieval_interface_samsara._get_cached_api_token", return_value="tok")
    @patch("src.retrieval_interface_samsara.requests.get")
    def test_request_media_metadata_media_list_empty(
        self, mock_get, mock_token
    ):
        """Test returning None when the response contains data but the media list is empty."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"data": {"media": []}}
        mock_get.return_value = mock_response

        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)
        result = request_media_metadata("v1", start, end, TEST_BUSINESS_ID)

        assert result is None


class TestWithinTolerance:
    """Tests for within_tolerance function."""

    def test_within_tolerance_inside_window(self):
        """Test returning True when the candidate is within the match tolerance."""
        ref = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        candidate = datetime(2024, 1, 1, 12, 0, 1, tzinfo=timezone.utc)
        assert within_tolerance(candidate, ref) is True

    def test_within_tolerance_outside_window(self):
        """Test returning False when the candidate exceeds the match tolerance."""
        ref = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        candidate = datetime(2024, 1, 1, 12, 0, 5, tzinfo=timezone.utc)
        assert within_tolerance(candidate, ref) is False

    def test_within_tolerance_exact_match(self):
        """Test returning True when the candidate is exactly equal to the reference."""
        ref = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        assert within_tolerance(ref, ref) is True


class TestFindMatchingVideo:
    """Tests for find_matching_video function."""

    def test_find_matching_video_time_on_match(self):
        """Test returning the URL and availableAtTime for a media item matching the time window."""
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

    def test_find_matching_video_no_item_matches_time_window(self):
        """Test returning None when no media item falls within the tolerance window."""
        media_items = [
            {
                "mediaType": "videoHighRes",
                "startTime": "2024-01-01T12:10:00Z",
                "endTime": "2024-01-01T12:11:00Z",
                "urlInfo": {"url": "https://example.com/video.mp4"},
            }
        ]
        start_ref = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end_ref = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)

        assert find_matching_video(media_items, start_ref, end_ref) is None

    def test_find_matching_video_high_res_media_types(self):
        """Test skipping media items whose type is not videoHighRes."""
        media_items = [
            {
                "mediaType": "image",
                "startTime": "2024-01-01T12:00:00Z",
                "endTime": "2024-01-01T12:01:00Z",
                "urlInfo": {"url": "https://example.com/image.jpg"},
            }
        ]
        start_ref = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end_ref = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)

        assert find_matching_video(media_items, start_ref, end_ref) is None

    def test_find_matching_video_unparseable_timestamps(self):
        """Test skipping a media item whose startTime or endTime cannot be parsed."""
        media_items = [
            {
                "mediaType": "videoHighRes",
                "startTime": "not-a-date",
                "endTime": "also-not-a-date",
                "urlInfo": {"url": "https://example.com/video.mp4"},
            }
        ]
        start_ref = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end_ref = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)

        assert find_matching_video(media_items, start_ref, end_ref) is None

    def test_find_matching_video_skips_item_without_url_info(self):
        """Test skipping a matching media item that has no urlInfo field."""
        media_items = [
            {
                "mediaType": "videoHighRes",
                "startTime": "2024-01-01T12:00:00Z",
                "endTime": "2024-01-01T12:01:00Z",
                "urlInfo": None,
            }
        ]
        start_ref = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end_ref = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)

        assert find_matching_video(media_items, start_ref, end_ref) is None


class TestGetRetrievalMedia:
    """Tests for get_retrieval_media function."""

    @patch("src.retrieval_interface_samsara._get_cached_api_token", return_value="tok")
    @patch("src.retrieval_interface_samsara.requests.get")
    def test_get_retrieval_media_success(self, mock_get, mock_token):
        """Test returning the media list when the retrieval API responds successfully."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "data": {"media": [{"mediaType": "videoHighRes", "url": "https://example.com/v.mp4"}]}
        }
        mock_get.return_value = mock_response

        result = get_retrieval_media("ret-id-123", TEST_BUSINESS_ID)

        assert result is not None
        assert len(result) == 1

    @patch("src.retrieval_interface_samsara._get_cached_api_token", return_value="tok")
    @patch("src.retrieval_interface_samsara.requests.get")
    def test_get_retrieval_media_none_on_error_status(self, mock_get, mock_token):
        """Test returning None when the retrieval API returns a non-200 status code."""
        mock_response = MagicMock()
        mock_response.status_code = 404
        mock_response.text = "Not found"
        mock_get.return_value = mock_response

        result = get_retrieval_media("ret-id-123", TEST_BUSINESS_ID)

        assert result is None

    @patch("src.retrieval_interface_samsara._get_cached_api_token", return_value="tok")
    @patch("src.retrieval_interface_samsara.requests.get")
    def test_get_retrieval_media_media_list_is_empty(
        self, mock_get, mock_token
    ):
        """Test returning None when the retrieval response contains no media items."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"data": {"media": []}}
        mock_get.return_value = mock_response

        result = get_retrieval_media("ret-id-123", TEST_BUSINESS_ID)

        assert result is None

    @patch("src.retrieval_interface_samsara._get_cached_api_token", return_value="tok")
    @patch("src.retrieval_interface_samsara.requests.get")
    def test_get_retrieval_media_request_exception(
        self, mock_get, mock_token
    ):
        """Test returning None when a network exception occurs during the retrieval request."""
        mock_get.side_effect = requests.exceptions.RequestException("timeout")

        result = get_retrieval_media("ret-id-123", TEST_BUSINESS_ID)

        assert result is None


class TestDownloadVideo:
    """Tests for download_video function."""

    @patch("src.retrieval_interface_samsara.requests.get")
    def test_download_video_success(self, mock_get):
        """Test returning the path to the downloaded temp file when the download succeeds."""
        mock_response = MagicMock()
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_response.status_code = 200
        mock_response.iter_content.return_value = [b"chunk1", b"chunk2"]
        mock_get.return_value = mock_response

        result = download_video("https://example.com/video.mp4")

        assert result is not None
        assert result.endswith("video.mp4")

    @patch("src.retrieval_interface_samsara.requests.get")
    def test_download_video_none_on_error_status(self, mock_get):
        """Test returning None when the server responds with a non-200 status code."""
        mock_response = MagicMock()
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_response.status_code = 404
        mock_get.return_value = mock_response

        result = download_video("https://example.com/video.mp4")

        assert result is None

    @patch("src.retrieval_interface_samsara.requests.get")
    def test_download_video_request_exception(self, mock_get):
        """Test returning None when a network exception occurs during the download."""
        mock_get.side_effect = Exception("Connection refused")

        result = download_video("https://example.com/video.mp4")

        assert result is None
