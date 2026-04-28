"""
Tests for retrieval_interface_motive module.
"""

import uuid
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, MagicMock
import requests
import pytest

import src.providers.motive as motive_module
from src.providers.motive import (
    _calculate_duration,
    _get_cached_api_token,
    _make_headers,
    _resolve_business_name,
    download_video,
    find_matching_video,
    find_ready_video,
    format_iso_datetime,
    get_api_token,
    get_fleet_vehicles,
    get_retrieval_media,
    parse_iso_datetime,
    request_video,
    SECRET_NAME_PREFIX,
    _API_TOKEN_CACHE,
    HTTP_CODE_CONFLICT,
    HTTP_CODE_CREATED,
    HTTP_CODE_TOO_MANY_REQUESTS,
)

BUSINESS_ID = uuid.UUID("00000000-0000-0000-0000-000000000002")
TEST_API_TOKEN = "motive-test-api-key-xyz"


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _make_response(status_code=200, json_body=None, text="", headers=None):
    """Build a mock requests.Response."""
    mock_resp = MagicMock()
    mock_resp.status_code = status_code
    mock_resp.json.return_value = json_body or {}
    mock_resp.text = text
    mock_resp.headers = headers or {}
    return mock_resp


@pytest.fixture(autouse=True)
def clear_token_cache():
    """Reset the in-memory API token cache before every test."""
    _API_TOKEN_CACHE.clear()
    yield
    _API_TOKEN_CACHE.clear()


@pytest.fixture
def patched_token():
    """Patch _get_cached_api_token so tests bypass Secret Manager."""
    with patch(
        "src.providers.motive._get_cached_api_token",
        return_value=TEST_API_TOKEN,
    ) as mock:
        yield mock


# ---------------------------------------------------------------------------
# parse_iso_datetime
# ---------------------------------------------------------------------------

class TestParseISODatetime:
    """Tests for parse_iso_datetime function."""

    def test_parse_iso_datetime_z_suffix(self):
        """Test parsing ISO datetime string with Z suffix successfully."""
        result = parse_iso_datetime("2024-03-01T08:00:00Z")
        assert isinstance(result, datetime)
        assert result.tzinfo is not None

    def test_parse_iso_datetime_explicit_utc_offset(self):
        """Test parsing ISO datetime string with explicit UTC offset successfully."""
        result = parse_iso_datetime("2024-03-01T08:00:00+00:00")
        assert isinstance(result, datetime)
        assert result.tzinfo is not None

    def test_parse_iso_datetime_microseconds_preserved(self):
        """Test parsing ISO datetime string with microseconds successfully."""
        result = parse_iso_datetime("2024-03-01T08:00:00.654321+00:00")
        assert result.microsecond == 654321

    def test_parse_iso_datetime_naive_defaults_to_utc(self):
        """Test parsing naive ISO datetime string defaults to UTC timezone."""
        result = parse_iso_datetime("2024-03-01T08:00:00")
        assert result.tzinfo is not None
        assert result.tzinfo == timezone.utc

    def test_parse_iso_datetime_space_separator_with_timezone(self):
        """Test parsing ISO datetime string using a space separator instead of T."""
        result = parse_iso_datetime("2024-03-01 08:00:00+00:00")
        assert isinstance(result, datetime)
        assert result.tzinfo is not None

    def test_parse_iso_datetime_space_separator_naive(self):
        """Test parsing naive datetime string with space separator defaults to UTC."""
        result = parse_iso_datetime("2024-03-01 08:00:00")
        assert result.tzinfo == timezone.utc

    def test_parse_iso_datetime_invalid_format(self):
        """Test raising ValueError when the datetime string has an unrecognised format."""
        with pytest.raises(ValueError):
            parse_iso_datetime("not-a-date")

    def test_parse_iso_datetime_non_string_input(self):
        """Test raising ValueError when the input is not a string."""
        with pytest.raises(ValueError):
            parse_iso_datetime(20240301)


# ---------------------------------------------------------------------------
# format_iso_datetime
# ---------------------------------------------------------------------------

class TestFormatISODatetime:
    """Tests for format_iso_datetime function."""

    def test_format_iso_datetime_utc_aware_datetime(self):
        """Test formatting a UTC-aware datetime to ISO 8601 Z-suffix string successfully."""
        dt = datetime(2024, 3, 1, 8, 0, 0, tzinfo=timezone.utc)
        assert format_iso_datetime(dt) == "2024-03-01T08:00:00Z"

    def test_format_iso_datetime_naive_treated_as_utc(self):
        """Test formatting a naive datetime appends Z suffix treating it as UTC."""
        dt = datetime(2024, 3, 1, 8, 0, 0)
        result = format_iso_datetime(dt)
        assert result == "2024-03-01T08:00:00Z"

    def test_format_iso_datetime_non_utc_timezone_converted(self):
        """Test formatting a non-UTC datetime converts it to UTC before formatting."""
        dt = datetime(2024, 3, 1, 11, 0, 0, tzinfo=timezone(timedelta(hours=3)))
        result = format_iso_datetime(dt)
        assert result == "2024-03-01T08:00:00Z"


# ---------------------------------------------------------------------------
# _resolve_business_name
# ---------------------------------------------------------------------------

class TestResolveBusinessName:
    """Tests for _resolve_business_name function."""

    @patch("src.providers.motive.get_business_name", return_value="fleet-co")
    def test_resolve_business_name_success(self, mock_db):
        """Test returning the business name successfully when the database lookup succeeds."""
        result = _resolve_business_name(BUSINESS_ID)
        assert result == "fleet-co"
        mock_db.assert_called_once_with(BUSINESS_ID)

    @patch("src.providers.motive.get_business_name", return_value=None)
    def test_resolve_business_name_return_name_none(self, mock_db):
        """Test raising ValueError when the database returns None for the business name."""
        with pytest.raises(ValueError, match="Could not resolve business_name"):
            _resolve_business_name(BUSINESS_ID)

    @patch("src.providers.motive.get_business_name", return_value="")
    def test_resolve_business_name_return_name_empty(self, mock_db):
        """Test raising ValueError when the database returns an empty string for the business name."""
        with pytest.raises(ValueError, match="Could not resolve business_name"):
            _resolve_business_name(BUSINESS_ID)


# ---------------------------------------------------------------------------
# get_api_token
# ---------------------------------------------------------------------------

class TestGetApiToken:
    """Tests for get_api_token function."""

    @patch("src.providers.motive.secretmanager.SecretManagerServiceClient")
    def test_get_api_token_return_token_successfully(self, mock_client_cls):
        """Test returning the decoded API token from Secret Manager successfully."""
        mock_client = MagicMock()
        mock_client_cls.return_value = mock_client
        mock_response = MagicMock()
        mock_response.payload.data = TEST_API_TOKEN.encode("UTF-8")
        mock_client.access_secret_version.return_value = mock_response

        result = get_api_token("fleet-co")

        assert result == TEST_API_TOKEN
        expected_name = f"{SECRET_NAME_PREFIX}fleet-co/versions/latest"
        mock_client.access_secret_version.assert_called_once_with(name=expected_name)

    @patch("src.providers.motive.secretmanager.SecretManagerServiceClient")
    def test_get_api_token_raises_original_exception(self, mock_client_cls):
        """Test raising the original exception when Secret Manager access fails."""
        mock_client = MagicMock()
        mock_client_cls.return_value = mock_client
        mock_client.access_secret_version.side_effect = Exception("Permission denied")

        with pytest.raises(Exception, match="Permission denied"):
            get_api_token("fleet-co")


# ---------------------------------------------------------------------------
# _get_cached_api_token
# ---------------------------------------------------------------------------

class TestGetCachedApiToken:
    """Tests for _get_cached_api_token function."""

    @patch("src.providers.motive.get_api_token", return_value=TEST_API_TOKEN)
    @patch("src.providers.motive._resolve_business_name", return_value="fleet-co")
    def test_get_cached_api_token_first_call(self, mock_name, mock_token):
        """Test fetching the token from Secret Manager and caching it on the first call."""
        result = _get_cached_api_token(BUSINESS_ID)
        assert result == TEST_API_TOKEN
        mock_token.assert_called_once_with("fleet-co")

    @patch("src.providers.motive.get_api_token", return_value=TEST_API_TOKEN)
    @patch("src.providers.motive._resolve_business_name", return_value="fleet-co")
    def test_get_cached_api_token_returns_cached(self, mock_name, mock_token):
        """Test returning the cached token on subsequent calls without hitting Secret Manager."""
        _get_cached_api_token(BUSINESS_ID)
        _get_cached_api_token(BUSINESS_ID)
        mock_token.assert_called_once()

    @patch("src.providers.motive.get_api_token", return_value=TEST_API_TOKEN)
    @patch("src.providers.motive._resolve_business_name", return_value="fleet-co")
    def test_get_cached_api_token_fetches_separately(self, mock_name, mock_token):
        """Test fetching a separate token for each distinct business_id."""
        other_id = uuid.UUID("00000000-0000-0000-0000-000000000099")
        _get_cached_api_token(BUSINESS_ID)
        _get_cached_api_token(other_id)
        assert mock_token.call_count == 2


# ---------------------------------------------------------------------------
# _make_headers
# ---------------------------------------------------------------------------

class TestMakeHeaders:
    """Tests for _make_headers function."""

    def test_make_headers_returns_x_api_key_header(self, patched_token):
        """Test returning a dict with the X-Api-Key header set to the cached token."""
        headers = _make_headers(BUSINESS_ID)
        assert headers == {"X-Api-Key": TEST_API_TOKEN}
        patched_token.assert_called_once_with(BUSINESS_ID)


# ---------------------------------------------------------------------------
# _calculate_duration
# ---------------------------------------------------------------------------

class TestCalculateDuration:
    """Tests for _calculate_duration function."""

    def test_calculate_duration_one_minute_clip(self):
        """Test returning 1 when the clip duration is exactly one minute."""
        result = _calculate_duration("2024-03-01T08:00:00Z", "2024-03-01T08:01:00Z")
        assert result == 1

    def test_calculate_duration_two_minute_clip(self):
        """Test returning 2 when the clip duration is exactly two minutes."""
        result = _calculate_duration("2024-03-01T08:00:00Z", "2024-03-01T08:02:00Z")
        assert result == 2

    def test_calculate_duration_three_minute(self):
        """Test returning 3 when the clip duration is exactly three minutes."""
        result = _calculate_duration("2024-03-01T08:00:00Z", "2024-03-01T08:03:00Z")
        assert result == 3

    def test_calculate_duration_rounds_up_minutes(self):
        """Test rounding a 90-second clip up to the next allowed duration of 2 minutes."""
        result = _calculate_duration("2024-03-01T08:00:00Z", "2024-03-01T08:01:30Z")
        assert result == 2

    def test_calculate_duration_rounds_up_one_second(self):
        """Test rounding a clip one second over a minute up to the next allowed duration."""
        result = _calculate_duration("2024-03-01T08:00:00Z", "2024-03-01T08:01:01Z")
        assert result == 2

    def test_calculate_duration_caps_at_maximum(self):
        """Test capping the duration at the maximum allowed value when the clip is too long."""
        result = _calculate_duration("2024-03-01T08:00:00Z", "2024-03-01T08:10:00Z")
        assert result == 3

    def test_calculate_duration_logs_warning(self):
        """Test logging a warning when the requested duration exceeds the maximum allowed value."""
        with patch.object(motive_module.logger, "warning") as mock_warn:
            result = _calculate_duration("2024-03-01T08:00:00Z", "2024-03-01T08:10:00Z")
        assert result == 3
        mock_warn.assert_called_once()
        assert "capping" in mock_warn.call_args[0][0]


# ---------------------------------------------------------------------------
# request_video
# ---------------------------------------------------------------------------

class TestRequestVideo:
    """Tests for request_video function."""

    def test_request_video_returns_mock_values(self, patched_token):
        """Test returning dry-run mock values without making any API calls."""
        recall_id, lowres, status_code, message = request_video(
            "vehicle-001",
            "2024-03-01T08:00:00Z",
            "2024-03-01T08:01:00Z",
            BUSINESS_ID,
            dry_run=True,
        )
        assert recall_id == "dry-run-mock-recall-id"
        assert lowres is None
        assert status_code == HTTP_CODE_CREATED
        assert message == "dry-run"
        patched_token.assert_not_called()

    @patch("src.providers.motive.requests.post")
    def test_request_video_success(self, mock_post, patched_token):
        """Test returning the recall_id and 201 status on a successful video recall request."""
        mock_post.return_value = _make_response(
            status_code=201,
            json_body={"id": "recall-abc-123"},
        )
        recall_id, lowres, status_code, message = request_video(
            "vehicle-001",
            "2024-03-01T08:00:00Z",
            "2024-03-01T08:01:00Z",
            BUSINESS_ID,
        )
        assert recall_id == "recall-abc-123"
        assert lowres is None
        assert status_code == 201
        assert message is None

    @patch("src.providers.motive.requests.post")
    def test_request_video_payload_fields(self, mock_post, patched_token):
        """Test sending all required payload fields in the video recall POST request."""
        mock_post.return_value = _make_response(status_code=201, json_body={"id": "x"})
        request_video(
            "vehicle-001",
            "2024-03-01T08:00:00Z",
            "2024-03-01T08:01:00Z",
            BUSINESS_ID,
        )
        _, kwargs = mock_post.call_args
        payload = kwargs["json"]
        assert payload["vehicle_number"] == "vehicle-001"
        assert payload["start_time"] == "2024-03-01T08:00:00Z"
        assert payload["recall_type"] == "regular"
        assert payload["duration"] == 1

    @patch("src.providers.motive.requests.post")
    def test_request_video_returns_error_key_message(self, mock_post, patched_token):
        """Test returning None recall_id with 429 status when API responds with rate limit error message."""
        mock_post.return_value = _make_response(
            status_code=429,
            json_body={"error": "Rate limit exceeded"},
            headers={"Retry-After": "30"},
        )
        recall_id, lowres, status_code, message = request_video(
            "vehicle-001",
            "2024-03-01T08:00:00Z",
            "2024-03-01T08:01:00Z",
            BUSINESS_ID,
        )
        assert recall_id is None
        assert lowres is None
        assert status_code == 429
        assert message == "Rate limit exceeded"

    @patch("src.providers.motive.requests.post")
    def test_request_video_returns_fallback(self, mock_post, patched_token):
        """Test returning a fallback Retry-After message when the 429 response has no error field."""
        mock_post.return_value = _make_response(
            status_code=429,
            json_body={},
            headers={"Retry-After": "60"},
        )
        recall_id, lowres, status_code, message = request_video(
            "vehicle-001",
            "2024-03-01T08:00:00Z",
            "2024-03-01T08:01:00Z",
            BUSINESS_ID,
        )
        assert recall_id is None
        assert status_code == 429
        assert "60" in message

    @patch("src.providers.motive.requests.post")
    def test_request_video_conflict_returns_none_with_409(self, mock_post, patched_token):
        """Test returning None recall_id with 409 status when the same request already exists."""
        mock_post.return_value = _make_response(
            status_code=409,
            json_body={"error": "A video recall request with the same parameters already exists"},
        )
        recall_id, lowres, status_code, message = request_video(
            "vehicle-001",
            "2024-03-01T08:00:00Z",
            "2024-03-01T08:01:00Z",
            BUSINESS_ID,
        )
        assert recall_id is None
        assert lowres is None
        assert status_code == HTTP_CODE_CONFLICT
        assert message == "conflict"

    @patch("src.providers.motive.requests.post")
    def test_request_video_http_error(self, mock_post, patched_token):
        """Test returning None recall_id and error message on a non-201 non-429 HTTP status."""
        mock_post.return_value = _make_response(
            status_code=400,
            json_body={"error": "Invalid vehicle number"},
            text="Invalid vehicle number",
        )
        recall_id, lowres, status_code, message = request_video(
            "vehicle-001",
            "2024-03-01T08:00:00Z",
            "2024-03-01T08:01:00Z",
            BUSINESS_ID,
        )
        assert recall_id is None
        assert lowres is None
        assert status_code == 400
        assert message == "Invalid vehicle number"

    @patch("src.providers.motive.requests.post")
    def test_request_video_falls_back_no_error_key(self, mock_post, patched_token):
        """Test using response.text as the error message when the error JSON key is absent."""
        mock_post.return_value = _make_response(
            status_code=500,
            json_body={},
            text="Internal Server Error",
        )
        recall_id, lowres, status_code, message = request_video(
            "vehicle-001",
            "2024-03-01T08:00:00Z",
            "2024-03-01T08:01:00Z",
            BUSINESS_ID,
        )
        assert recall_id is None
        assert status_code == 500
        assert message == "Internal Server Error"

    @patch("src.providers.motive.requests.post")
    def test_request_video_exception_returns_none_and_zero_status(self, mock_post, patched_token):
        """Test returning None recall_id and status 0 when a network exception occurs."""
        mock_post.side_effect = requests.exceptions.ConnectionError("network down")
        recall_id, lowres, status_code, message = request_video(
            "vehicle-001",
            "2024-03-01T08:00:00Z",
            "2024-03-01T08:01:00Z",
            BUSINESS_ID,
        )
        assert recall_id is None
        assert lowres is None
        assert status_code == 0
        assert "network down" in message


# ---------------------------------------------------------------------------
# get_retrieval_media
# ---------------------------------------------------------------------------

class TestGetRetrievalMedia:
    """Tests for get_retrieval_media function."""

    @patch("src.providers.motive.requests.get")
    def test_get_retrieval_media_returns_cameras_list(self, mock_get, patched_token):
        """Test returning the cameras list when the API reports ready camera data."""
        cameras = [
            {"position": "front_facing", "status": "success", "download_url": "https://example.com/v.mp4"}
        ]
        mock_get.return_value = _make_response(
            status_code=200,
            json_body={"cameras": cameras, "status": "completed"},
        )
        result = get_retrieval_media("recall-001", BUSINESS_ID)

        assert result is not None
        assert len(result) == 1
        assert result[0]["position"] == "front_facing"

    @patch("src.providers.motive.requests.get")
    def test_get_retrieval_media_cameras_list_is_empty(self, mock_get, patched_token):
        """Test returning None when the API response contains no cameras yet."""
        mock_get.return_value = _make_response(
            status_code=200,
            json_body={"cameras": [], "status": "pending"},
        )
        assert get_retrieval_media("recall-001", BUSINESS_ID) is None

    @patch("src.providers.motive.requests.get")
    def test_get_retrieval_media_cameras_key_missing(self, mock_get, patched_token):
        """Test returning None when the cameras key is absent from the API response."""
        mock_get.return_value = _make_response(status_code=200, json_body={})
        assert get_retrieval_media("recall-001", BUSINESS_ID) is None

    @patch("src.providers.motive.requests.get")
    def test_get_retrieval_media_non_200_status(self, mock_get, patched_token):
        """Test returning None when the API responds with a non-200 HTTP status."""
        mock_get.return_value = _make_response(status_code=404, text="Not found")
        assert get_retrieval_media("recall-001", BUSINESS_ID) is None

    @patch("src.providers.motive.requests.get")
    def test_get_retrieval_media_request_exception(self, mock_get, patched_token):
        """Test returning None when a network exception occurs during the status poll."""
        mock_get.side_effect = requests.exceptions.ConnectionError("timeout")
        assert get_retrieval_media("recall-001", BUSINESS_ID) is None

    @patch("src.providers.motive.requests.get")
    def test_get_retrieval_media_calls_correct_url(self, mock_get, patched_token):
        """Test constructing the request URL with the recall_id path segment correctly."""
        mock_get.return_value = _make_response(
            status_code=200,
            json_body={"cameras": [{"position": "front_facing", "status": "success"}]},
        )
        get_retrieval_media("recall-xyz", BUSINESS_ID)
        called_url = mock_get.call_args[0][0]
        assert called_url.endswith("/recall-xyz")


# ---------------------------------------------------------------------------
# get_fleet_vehicles
# ---------------------------------------------------------------------------

class TestGetFleetVehicles:
    """Tests for get_fleet_vehicles function."""

    @patch("src.providers.motive.requests.get")
    def test_get_fleet_vehicles_returns_vehicles(self, mock_get, patched_token):
        """Test returning a list of vehicle dicts with id mapped to vehicle_number."""
        mock_get.return_value = _make_response(
            status_code=200,
            json_body={
                "vehicles": [
                    {"id": 1, "number": "TRUCK001", "make": "Freightliner", "model": "Cascadia"},
                    {"id": 2, "number": "TRUCK002", "make": "Peterbilt", "model": "579"},
                ],
                "pagination": {"total": 2, "per_page": 100, "page_no": 1},
            },
        )
        result = get_fleet_vehicles(BUSINESS_ID)
        assert len(result) == 2
        assert result[0]["id"] == "TRUCK001"
        assert result[1]["id"] == "TRUCK002"

    @patch("src.providers.motive.requests.get")
    def test_get_fleet_vehicles_non_200_returns_empty(self, mock_get, patched_token):
        """Test returning an empty list when the API responds with a non-200 status."""
        mock_get.return_value = _make_response(status_code=403, text="Forbidden")
        assert get_fleet_vehicles(BUSINESS_ID) == []

    @patch("src.providers.motive.requests.get")
    def test_get_fleet_vehicles_request_exception_returns_empty(self, mock_get, patched_token):
        """Test returning an empty list when a network exception occurs."""
        mock_get.side_effect = requests.exceptions.ConnectionError("timeout")
        assert get_fleet_vehicles(BUSINESS_ID) == []

    @patch("src.providers.motive.requests.get")
    def test_get_fleet_vehicles_paginates(self, mock_get, patched_token):
        """Test fetching all pages when total exceeds per_page."""
        page1 = _make_response(
            status_code=200,
            json_body={
                "vehicles": [{"id": 1, "number": "T001", "make": "", "model": ""}],
                "pagination": {"total": 2, "per_page": 1, "page_no": 1},
            },
        )
        page2 = _make_response(
            status_code=200,
            json_body={
                "vehicles": [{"id": 2, "number": "T002", "make": "", "model": ""}],
                "pagination": {"total": 2, "per_page": 1, "page_no": 2},
            },
        )
        mock_get.side_effect = [page1, page2]
        result = get_fleet_vehicles(BUSINESS_ID)
        assert len(result) == 2
        assert mock_get.call_count == 2


# ---------------------------------------------------------------------------
# find_matching_video
# ---------------------------------------------------------------------------

class TestFindMatchingVideo:
    """Tests for find_matching_video interface wrapper."""

    def test_find_matching_video_delegates_to_find_ready_video(self):
        """Test that find_matching_video returns the same result as find_ready_video."""
        cameras = [
            {
                "position": "front_facing",
                "status": "success",
                "download_url": "https://example.com/video.mp4",
                "expires_at": "2024-03-01T09:00:00Z",
            }
        ]
        result = find_matching_video(cameras)
        assert result is not None
        url, _ = result
        assert url == "https://example.com/video.mp4"

    def test_find_matching_video_ignores_time_params(self):
        """Test that time ref params are accepted but do not affect the result."""
        from datetime import datetime, timezone
        cameras = [
            {"position": "front_facing", "status": "success", "download_url": "https://example.com/v.mp4"}
        ]
        start = datetime(2024, 1, 1, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 0, 1, tzinfo=timezone.utc)
        result_with_times = find_matching_video(cameras, start, end)
        result_without = find_matching_video(cameras)
        assert result_with_times == result_without

    def test_find_matching_video_returns_none_on_empty(self):
        """Test returning None when no cameras are ready."""
        assert find_matching_video([]) is None


# ---------------------------------------------------------------------------
# find_ready_video
# ---------------------------------------------------------------------------

class TestFindReadyVideo:
    """Tests for find_ready_video function."""

    def test_find_ready_video_returns_success(self):
        """Test returning the download URL and expires_at for a successful front-facing camera."""
        cameras = [
            {
                "position": "front_facing",
                "status": "success",
                "download_url": "https://example.com/video.mp4",
                "expires_at": "2024-03-01T09:00:00Z",
            }
        ]
        result = find_ready_video(cameras)
        assert result is not None
        url, expires_at = result
        assert url == "https://example.com/video.mp4"
        assert expires_at == "2024-03-01T09:00:00Z"

    def test_find_ready_video_list_is_empty(self):
        """Test returning None when the cameras list is empty."""
        assert find_ready_video([]) is None

    def test_find_ready_video_non_success_status(self):
        """Test returning None when the front-facing camera status is not success."""
        cameras = [
            {"position": "front_facing", "status": "pending", "download_url": "https://example.com/v.mp4"}
        ]
        assert find_ready_video(cameras) is None

    def test_find_ready_video_wrong_position(self):
        """Test returning None when no camera has the front_facing position."""
        cameras = [
            {"position": "rear_facing", "status": "success", "download_url": "https://example.com/v.mp4"}
        ]
        assert find_ready_video(cameras) is None

    def test_find_ready_video_skips_front_facing_camera(self):
        """Test returning None when the front-facing camera has no download_url."""
        cameras = [{"position": "front_facing", "status": "success", "download_url": None}]
        assert find_ready_video(cameras) is None

    def test_find_ready_video_skips_non_front_facing(self):
        """Test returning the front-facing match after skipping a non-front-facing camera."""
        cameras = [
            {"position": "rear_facing", "status": "success", "download_url": "https://example.com/rear.mp4"},
            {
                "position": "front_facing",
                "status": "success",
                "download_url": "https://example.com/front.mp4",
                "expires_at": "2024-03-01T09:00:00Z",
            },
        ]
        result = find_ready_video(cameras)
        assert result is not None
        url, _ = result
        assert "front" in url

    def test_find_ready_video_returns_none(self):
        """Test returning None and logging when no successful front-facing camera is found."""
        cameras = [{"position": "side", "status": "success", "download_url": "https://example.com/v.mp4"}]
        with patch.object(motive_module.logger, "info") as mock_info:
            result = find_ready_video(cameras)
        assert result is None
        mock_info.assert_called_once()

    def test_find_ready_video_expires(self):
        """Test returning None as expires_at when the camera dict has no expires_at field."""
        cameras = [
            {"position": "front_facing", "status": "success", "download_url": "https://example.com/v.mp4"}
        ]
        url, expires_at = find_ready_video(cameras)
        assert expires_at is None


# ---------------------------------------------------------------------------
# download_video
# ---------------------------------------------------------------------------

class TestDownloadVideo:
    """Tests for download_video function."""

    @patch("src.providers.motive.requests.get")
    def test_download_video_success(self, mock_get, tmp_path):
        """Test returning the local file path after successfully streaming video chunks."""
        mock_response = MagicMock()
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_response.status_code = 200
        mock_response.iter_content.return_value = [b"chunk1", b"chunk2"]
        mock_get.return_value = mock_response

        with patch("src.providers.motive.tempfile.mkdtemp", return_value=str(tmp_path)):
            result = download_video("https://example.com/video.mp4")

        assert result is not None
        assert result.endswith("video.mp4")

    @patch("src.providers.motive.requests.get")
    def test_download_video_non_200_status(self, mock_get):
        """Test returning None when the download URL responds with a non-200 HTTP status."""
        mock_response = MagicMock()
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_response.status_code = 403
        mock_get.return_value = mock_response

        result = download_video("https://example.com/video.mp4")
        assert result is None

    @patch("src.providers.motive.requests.get")
    def test_download_video_request_exception(self, mock_get):
        """Test returning None when a network exception occurs during video download."""
        mock_get.side_effect = requests.exceptions.ConnectionError("connection refused")
        result = download_video("https://example.com/video.mp4")
        assert result is None

    @patch("src.providers.motive.requests.get")
    def test_download_video_generic_exception(self, mock_get):
        """Test returning None when an unexpected exception occurs during the download."""
        mock_get.side_effect = OSError("disk full")
        result = download_video("https://example.com/video.mp4")
        assert result is None

    @patch("src.providers.motive.requests.get")
    def test_download_video_skips_empty_chunks(self, mock_get, tmp_path):
        """Test writing only non-empty chunks to the file and still returning a valid path."""
        mock_response = MagicMock()
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_response.status_code = 200
        mock_response.iter_content.return_value = [b"data", b"", b"more"]
        mock_get.return_value = mock_response

        with patch("src.providers.motive.tempfile.mkdtemp", return_value=str(tmp_path)):
            result = download_video("https://example.com/video.mp4")

        assert result is not None
