"""
Tests for retrieval_interface_geotab module.
"""

import json
import uuid
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, MagicMock, call
import requests
import pytest

import src.retrieval_interface_geotab as geotab_module
from src.retrieval_interface_geotab import (
    _authenticate,
    _get_cached_session,
    _geotab_rpc,
    _resolve_business_name,
    _retry_with_reauth,
    datetime_to_iso_utc,
    download_video,
    find_matching_video,
    format_iso_datetime,
    get_api_token,
    get_fleet_vehicles,
    get_retrieval_media,
    parse_iso_datetime,
    request_media_metadata,
    request_video,
    DEFAULT_GEOTAB_SERVER,
    SECRET_NAME_PREFIX,
    _SESSION_CACHE,
)

BUSINESS_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")

TEST_CREDENTIALS = {
    "database": "testdb",
    "userName": "user@example.com",
    "sessionId": "session-abc-123",
}
TEST_SERVER = "my.geotab.com"

TEST_SECRET_JSON = json.dumps(
    {"database": "testdb", "userName": "user@example.com", "password": "secret"}
)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _make_rpc_response(result=None, error=None):
    """Build a mock requests.Response for a JSON-RPC call."""
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.raise_for_status = MagicMock()
    body = {}
    if error:
        body["error"] = error
    else:
        body["result"] = result
    mock_resp.json.return_value = body
    return mock_resp


@pytest.fixture(autouse=True)
def clear_session_cache():
    """Reset the in-memory session cache before every test."""
    _SESSION_CACHE.clear()
    yield
    _SESSION_CACHE.clear()


@pytest.fixture
def mock_geotab_env(monkeypatch):
    """Set minimum env vars the module reads at import / runtime."""
    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("GEOTAB_SOLUTION_ID", "sol-guid-0001")
    monkeypatch.setattr(geotab_module, "DEFAULT_SOLUTION_ID", "sol-guid-0001")
    return {"GEOTAB_SOLUTION_ID": "sol-guid-0001"}


@pytest.fixture
def patched_session():
    """Patch _get_cached_session so tests don't need to hit Secret Manager."""
    with patch(
        "src.retrieval_interface_geotab._get_cached_session",
        return_value=(TEST_CREDENTIALS, TEST_SERVER),
    ) as mock:
        yield mock


# ---------------------------------------------------------------------------
# parse_iso_datetime
# ---------------------------------------------------------------------------

class TestParseISODatetime:
    """Tests for parse_iso_datetime function."""

    def test_z_suffix(self):
        """Test parsing ISO datetime string with Z suffix successfully."""
        result = parse_iso_datetime("2024-01-01T12:00:00Z")
        assert isinstance(result, datetime)
        assert result.tzinfo is not None

    def test_explicit_offset(self):
        """Test parsing ISO datetime string with explicit UTC offset successfully."""
        result = parse_iso_datetime("2024-01-01T12:00:00+00:00")
        assert isinstance(result, datetime)
        assert result.tzinfo is not None

    def test_microseconds(self):
        """Test parsing ISO datetime string with microseconds successfully."""
        result = parse_iso_datetime("2024-01-01T12:00:00.123456+00:00")
        assert result.microsecond == 123456

    def test_no_timezone_defaults_utc(self):
        """Test parsing naive ISO datetime string defaults to UTC timezone."""
        result = parse_iso_datetime("2024-01-01T12:00:00")
        assert result.tzinfo is not None
        assert result.tzinfo == timezone.utc

    def test_invalid_format_raises(self):
        """Test raising ValueError when parsing an unrecognised datetime string."""
        with pytest.raises(ValueError):
            parse_iso_datetime("not-a-date")

    def test_non_string_raises(self):
        """Test raising ValueError when input is not a string."""
        with pytest.raises(ValueError):
            parse_iso_datetime(12345)


# ---------------------------------------------------------------------------
# format_iso_datetime
# ---------------------------------------------------------------------------

class TestFormatISODatetime:
    """Tests for format_iso_datetime function."""

    def test_utc_datetime(self):
        """Test formatting a UTC-aware datetime to ISO 8601 string successfully."""
        dt = datetime(2024, 6, 15, 10, 30, 0, tzinfo=timezone.utc)
        assert format_iso_datetime(dt) == "2024-06-15T10:30:00Z"

    def test_naive_datetime_treated_as_utc(self):
        """Test formatting a naive datetime treats it as UTC and appends Z."""
        dt = datetime(2024, 6, 15, 10, 30, 0)
        result = format_iso_datetime(dt)
        assert result.endswith("Z")

    def test_non_utc_timezone_converted(self):
        """Test formatting a non-UTC datetime converts it to UTC successfully."""
        dt = datetime(2024, 6, 15, 10, 30, 0, tzinfo=timezone(timedelta(hours=3)))
        result = format_iso_datetime(dt)
        assert result == "2024-06-15T07:30:00Z"


# ---------------------------------------------------------------------------
# datetime_to_iso_utc
# ---------------------------------------------------------------------------

class TestDatetimeToIsoUtc:
    """Tests for datetime_to_iso_utc function."""

    def test_rounds_to_nearest_second(self):
        """Test rounding microseconds >= 500000 up to the next second successfully."""
        dt = datetime(2024, 1, 1, 12, 0, 0, 600000, tzinfo=timezone.utc)
        result = datetime_to_iso_utc(dt)
        assert result == "2024-01-01T12:00:01Z"

    def test_no_rounding_below_half_second(self):
        """Test microseconds below 500000 are truncated without rounding up."""
        dt = datetime(2024, 1, 1, 12, 0, 0, 400000, tzinfo=timezone.utc)
        result = datetime_to_iso_utc(dt)
        assert result == "2024-01-01T12:00:00Z"

    def test_naive_datetime(self):
        """Test converting a naive datetime to ISO UTC string successfully."""
        dt = datetime(2024, 1, 1, 12, 0, 0)
        result = datetime_to_iso_utc(dt)
        assert result == "2024-01-01T12:00:00Z"

    def test_non_utc_timezone_converted(self):
        """Test converting a non-UTC aware datetime to UTC ISO string successfully."""
        dt = datetime(2024, 1, 1, 15, 0, 0, tzinfo=timezone(timedelta(hours=3)))
        result = datetime_to_iso_utc(dt)
        assert result == "2024-01-01T12:00:00Z"


# ---------------------------------------------------------------------------
# _geotab_rpc
# ---------------------------------------------------------------------------

class TestGeotabRpc:
    """Tests for _geotab_rpc function."""

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_success_returns_result(self, mock_post):
        """Test returning the result field from a successful JSON-RPC response."""
        mock_post.return_value = _make_rpc_response(result={"id": "abc"})
        result = _geotab_rpc(TEST_SERVER, "Get", {"typeName": "Device"})
        assert result == {"id": "abc"}

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_injects_credentials_into_params(self, mock_post):
        """Test injecting credentials into the params dict before sending the request."""
        mock_post.return_value = _make_rpc_response(result="ok")
        _geotab_rpc(TEST_SERVER, "Get", {"typeName": "Device"}, TEST_CREDENTIALS)
        _, kwargs = mock_post.call_args
        sent_params = kwargs["json"]["params"]
        assert sent_params["credentials"] == TEST_CREDENTIALS

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_rpc_error_raises_value_error(self, mock_post):
        """Test raising ValueError when the JSON-RPC response contains an error field."""
        mock_post.return_value = _make_rpc_response(
            error={"code": -32001, "message": "InvalidUserException", "data": {"type": "InvalidUserException"}}
        )
        with pytest.raises(ValueError, match="InvalidUserException"):
            _geotab_rpc(TEST_SERVER, "Get", {"typeName": "Device"})

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_http_error_propagates(self, mock_post):
        """Test raising HTTPError when the HTTP response has a non-2xx status."""
        bad_resp = MagicMock()
        bad_resp.raise_for_status.side_effect = requests.HTTPError("500 Server Error")
        mock_post.return_value = bad_resp
        with pytest.raises(requests.HTTPError):
            _geotab_rpc(TEST_SERVER, "Get", {})


# ---------------------------------------------------------------------------
# _authenticate
# ---------------------------------------------------------------------------

class TestAuthenticate:
    """Tests for _authenticate function."""

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_no_redirect(self, mock_post):
        """Test authentication succeeds without server redirect."""
        mock_post.return_value = _make_rpc_response(result={
            "credentials": TEST_CREDENTIALS,
            "path": DEFAULT_GEOTAB_SERVER,
        })
        credentials, server = _authenticate("testdb", "user@example.com", "pw")
        assert credentials["sessionId"] == "session-abc-123"
        assert server == DEFAULT_GEOTAB_SERVER
        assert mock_post.call_count == 1

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_redirect_to_different_server(self, mock_post):
        """Test authentication re-authenticates against redirected server."""
        first_response = _make_rpc_response(result={
            "credentials": {},
            "path": "my3.geotab.com",
        })
        second_response = _make_rpc_response(result={
            "credentials": TEST_CREDENTIALS,
            "path": "my3.geotab.com",
        })
        mock_post.side_effect = [first_response, second_response]

        credentials, server = _authenticate("testdb", "user@example.com", "pw")
        assert server == "my3.geotab.com"
        assert credentials["sessionId"] == "session-abc-123"
        assert mock_post.call_count == 2

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_missing_session_id_raises(self, mock_post):
        """Test raising ValueError when the authentication response contains no sessionId."""
        mock_post.return_value = _make_rpc_response(result={
            "credentials": {"database": "testdb"},
            "path": DEFAULT_GEOTAB_SERVER,
        })
        with pytest.raises(ValueError, match="no sessionId"):
            _authenticate("testdb", "user@example.com", "pw")


# ---------------------------------------------------------------------------
# _resolve_business_name
# ---------------------------------------------------------------------------

class TestResolveBusinessName:
    """Tests for _resolve_business_name function."""

    @patch("src.retrieval_interface_geotab.get_business_name", return_value="acme-corp")
    def test_returns_name_when_found(self, mock_db):
        """Test returning the business name successfully when the database lookup succeeds."""
        result = _resolve_business_name(BUSINESS_ID)
        assert result == "acme-corp"
        mock_db.assert_called_once_with(BUSINESS_ID)

    @patch("src.retrieval_interface_geotab.get_business_name", return_value=None)
    def test_raises_when_name_is_none(self, mock_db):
        """Test raising ValueError when the database returns None for the business name."""
        with pytest.raises(ValueError, match="Could not resolve business_name"):
            _resolve_business_name(BUSINESS_ID)

    @patch("src.retrieval_interface_geotab.get_business_name", return_value="")
    def test_raises_when_name_is_empty_string(self, mock_db):
        """Test raising ValueError when the database returns an empty string for the business name."""
        with pytest.raises(ValueError, match="Could not resolve business_name"):
            _resolve_business_name(BUSINESS_ID)


# ---------------------------------------------------------------------------
# get_api_token
# ---------------------------------------------------------------------------

class TestGetApiToken:
    """Tests for get_api_token function."""

    @patch("src.retrieval_interface_geotab.secretmanager.SecretManagerServiceClient")
    def test_returns_decoded_secret_payload(self, mock_client_cls):
        """Test returning the decoded secret payload from Secret Manager successfully."""
        mock_client = MagicMock()
        mock_client_cls.return_value = mock_client
        mock_response = MagicMock()
        mock_response.payload.data = TEST_SECRET_JSON.encode("UTF-8")
        mock_client.access_secret_version.return_value = mock_response

        result = get_api_token("acme-corp")

        assert result == TEST_SECRET_JSON
        expected_name = f"{SECRET_NAME_PREFIX}acme-corp/versions/latest"
        mock_client.access_secret_version.assert_called_once_with(name=expected_name)

    @patch("src.retrieval_interface_geotab.secretmanager.SecretManagerServiceClient")
    def test_raises_and_logs_on_secret_manager_error(self, mock_client_cls):
        """Test raising the original exception when Secret Manager access fails."""
        mock_client = MagicMock()
        mock_client_cls.return_value = mock_client
        mock_client.access_secret_version.side_effect = Exception("Permission denied")

        with pytest.raises(Exception, match="Permission denied"):
            get_api_token("acme-corp")


# ---------------------------------------------------------------------------
# _get_cached_session
# ---------------------------------------------------------------------------

class TestGetCachedSession:
    """Tests for _get_cached_session function."""

    @patch("src.retrieval_interface_geotab._authenticate", return_value=(TEST_CREDENTIALS, TEST_SERVER))
    @patch("src.retrieval_interface_geotab.get_api_token", return_value=TEST_SECRET_JSON)
    @patch("src.retrieval_interface_geotab._resolve_business_name", return_value="acme")
    def test_authenticates_on_first_call(self, mock_name, mock_token, mock_auth):
        """Test performing a full authentication on the first call for a business."""
        credentials, server = _get_cached_session(BUSINESS_ID)
        assert credentials == TEST_CREDENTIALS
        assert server == TEST_SERVER
        mock_auth.assert_called_once()

    @patch("src.retrieval_interface_geotab._authenticate", return_value=(TEST_CREDENTIALS, TEST_SERVER))
    @patch("src.retrieval_interface_geotab.get_api_token", return_value=TEST_SECRET_JSON)
    @patch("src.retrieval_interface_geotab._resolve_business_name", return_value="acme")
    def test_returns_cached_session_on_second_call(self, mock_name, mock_token, mock_auth):
        """Test returning the cached session without re-authenticating on subsequent calls."""
        _get_cached_session(BUSINESS_ID)
        _get_cached_session(BUSINESS_ID)
        mock_auth.assert_called_once()

    @patch("src.retrieval_interface_geotab._authenticate", return_value=(TEST_CREDENTIALS, TEST_SERVER))
    @patch("src.retrieval_interface_geotab.get_api_token", return_value=TEST_SECRET_JSON)
    @patch("src.retrieval_interface_geotab._resolve_business_name", return_value="acme")
    def test_reauthenticates_when_cache_expired(self, mock_name, mock_token, mock_auth):
        """Test re-authenticating when the cached session has passed its expiry time."""
        bid_str = str(BUSINESS_ID)
        _SESSION_CACHE[bid_str] = {
            "credentials": TEST_CREDENTIALS,
            "server": TEST_SERVER,
            "expires_at": datetime.now(timezone.utc) - timedelta(seconds=1),
        }
        _get_cached_session(BUSINESS_ID)
        mock_auth.assert_called_once()


# ---------------------------------------------------------------------------
# _retry_with_reauth
# ---------------------------------------------------------------------------

class TestRetryWithReauth:
    """Tests for _retry_with_reauth function."""

    @patch(
        "src.retrieval_interface_geotab._get_cached_session",
        return_value=(TEST_CREDENTIALS, TEST_SERVER),
    )
    def test_clears_cache_and_reauths_on_invalid_user(self, mock_session):
        """Test clearing the session cache and re-authenticating on InvalidUserException."""
        _SESSION_CACHE[str(BUSINESS_ID)] = {"credentials": TEST_CREDENTIALS, "server": TEST_SERVER}
        exc = ValueError("MyGeotab API error InvalidUserException")
        result = _retry_with_reauth(BUSINESS_ID, exc)
        assert result == (TEST_CREDENTIALS, TEST_SERVER)
        assert str(BUSINESS_ID) not in _SESSION_CACHE

    @patch(
        "src.retrieval_interface_geotab._get_cached_session",
        return_value=(TEST_CREDENTIALS, TEST_SERVER),
    )
    def test_clears_cache_on_not_authenticated(self, mock_session):
        """Test re-authenticating and returning a fresh session on NotAuthenticatedException."""
        exc = ValueError("NotAuthenticatedException occurred")
        result = _retry_with_reauth(BUSINESS_ID, exc)
        assert result is not None

    def test_returns_none_for_non_auth_error(self):
        """Test returning None when the exception is not an authentication error."""
        exc = ValueError("Something else went wrong")
        result = _retry_with_reauth(BUSINESS_ID, exc)
        assert result is None


# ---------------------------------------------------------------------------
# get_fleet_vehicles
# ---------------------------------------------------------------------------

class TestGetFleetVehicles:
    """Tests for get_fleet_vehicles function."""

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_returns_device_list(self, mock_post, patched_session):
        """Test returning a list of device dicts from MyGeotab successfully."""
        devices = [{"id": "b1", "name": "Truck 1"}, {"id": "b2", "name": "Truck 2"}]
        mock_post.return_value = _make_rpc_response(result=devices)
        result = get_fleet_vehicles(BUSINESS_ID)
        assert len(result) == 2
        assert result[0]["name"] == "Truck 1"

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_returns_empty_list_on_api_error(self, mock_post, patched_session):
        """Test returning an empty list when the API responds with a JSON-RPC error."""
        mock_post.return_value = _make_rpc_response(
            error={"code": -1, "message": "Server error", "data": {"type": "ServerError"}}
        )
        result = get_fleet_vehicles(BUSINESS_ID)
        assert result == []

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_returns_empty_list_on_request_exception(self, mock_post, patched_session):
        """Test returning an empty list when a network exception occurs."""
        mock_post.side_effect = requests.exceptions.ConnectionError("timeout")
        result = get_fleet_vehicles(BUSINESS_ID)
        assert result == []

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_returns_empty_list_when_api_returns_none(self, mock_post, patched_session):
        """Test returning an empty list when the API result is None."""
        mock_post.return_value = _make_rpc_response(result=None)
        result = get_fleet_vehicles(BUSINESS_ID)
        assert result == []


# ---------------------------------------------------------------------------
# request_media_metadata
# ---------------------------------------------------------------------------

class TestRequestMediaMetadata:
    """Tests for request_media_metadata function."""

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_returns_media_file_list(self, mock_post, patched_session):
        """Test returning a list of MediaFile dicts for a device in the time window."""
        media_files = [
            {
                "id": "mf-001",
                "mediaType": "Video",
                "status": "Ready",
                "dateTime": "2024-01-01T12:00:00Z",
                "device": {"id": "b1"},
            }
        ]
        mock_post.return_value = _make_rpc_response(result=media_files)

        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)
        result = request_media_metadata("b1", start, end, BUSINESS_ID)

        assert result is not None
        assert len(result) == 1
        assert result[0]["id"] == "mf-001"

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_returns_none_when_no_records(self, mock_post, patched_session):
        """Test returning None when the API finds no MediaFile records for the device."""
        mock_post.return_value = _make_rpc_response(result=None)

        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)
        result = request_media_metadata("b1", start, end, BUSINESS_ID)

        assert result is None

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_returns_none_on_request_exception(self, mock_post, patched_session):
        """Test returning None when a network exception occurs during the API call."""
        mock_post.side_effect = requests.exceptions.ConnectionError("timeout")

        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)
        result = request_media_metadata("b1", start, end, BUSINESS_ID)

        assert result is None

    @patch("src.retrieval_interface_geotab._get_cached_session")
    @patch("src.retrieval_interface_geotab.requests.post")
    def test_retries_on_auth_error_and_succeeds(self, mock_post, mock_session):
        """Test retrying media metadata request successfully after NotAuthenticatedException."""
        media_files = [{"id": "mf-001", "mediaType": "Video", "status": "Ready", "dateTime": "2024-01-01T12:00:00Z"}]
        auth_error_resp = _make_rpc_response(
            error={"code": -32001, "message": "NotAuthenticatedException", "data": {"type": "NotAuthenticatedException"}}
        )
        success_resp = _make_rpc_response(result=media_files)

        mock_post.side_effect = [auth_error_resp, success_resp]
        mock_session.side_effect = [
            (TEST_CREDENTIALS, TEST_SERVER),
            (TEST_CREDENTIALS, TEST_SERVER),
        ]

        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)
        result = request_media_metadata("b1", start, end, BUSINESS_ID)

        assert result is not None
        assert result[0]["id"] == "mf-001"

    @patch("src.retrieval_interface_geotab._get_cached_session")
    @patch("src.retrieval_interface_geotab.requests.post")
    def test_returns_none_when_retry_after_reauth_also_fails(self, mock_post, mock_session):
        """Test returning None when RPC call fails again after successful re-authentication."""
        auth_error_resp = _make_rpc_response(
            error={"code": -32001, "message": "NotAuthenticatedException", "data": {"type": "NotAuthenticatedException"}}
        )
        retry_error_resp = _make_rpc_response(
            error={"code": -1, "message": "Internal server error", "data": {"type": "InternalError"}}
        )
        mock_post.side_effect = [auth_error_resp, retry_error_resp]
        mock_session.side_effect = [
            (TEST_CREDENTIALS, TEST_SERVER),
            (TEST_CREDENTIALS, TEST_SERVER),
        ]

        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)
        result = request_media_metadata("b1", start, end, BUSINESS_ID)

        assert result is None

    @patch("src.retrieval_interface_geotab._get_cached_session")
    @patch("src.retrieval_interface_geotab.requests.post")
    def test_returns_none_when_non_auth_value_error(self, mock_post, mock_session):
        """Test returning None without retry when catching a non-auth-related ValueError."""
        non_auth_error_resp = _make_rpc_response(
            error={"code": -32099, "message": "DatabaseException", "data": {"type": "DatabaseException"}}
        )
        mock_post.side_effect = [non_auth_error_resp]
        mock_session.return_value = (TEST_CREDENTIALS, TEST_SERVER)

        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)
        result = request_media_metadata("b1", start, end, BUSINESS_ID)

        assert result is None
        assert mock_post.call_count == 1


# ---------------------------------------------------------------------------
# find_matching_video
# ---------------------------------------------------------------------------

class TestFindMatchingVideo:
    """Tests for find_matching_video function."""

    def _make_item(self, media_type="Video", status="Ready",
                   date_time="2024-01-01T12:00:00Z", file_id="mf-001"):
        return {
            "id": file_id,
            "mediaType": media_type,
            "status": status,
            "dateTime": date_time,
        }

    def test_returns_descriptor_and_available_at_on_match(self):
        """Test returning a download descriptor and available_at string on a successful match."""
        items = [self._make_item()]
        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)
        result = find_matching_video(items, start, end, BUSINESS_ID)

        assert result is not None
        descriptor, available_at = result
        assert descriptor["id"] == "mf-001"
        assert descriptor["business_id"] == str(BUSINESS_ID)
        assert available_at == "2024-01-01T12:00:00Z"

    def test_skips_wrong_media_type(self):
        """Test returning None when the media item has a non-Video mediaType."""
        items = [self._make_item(media_type="Image")]
        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)
        assert find_matching_video(items, start, end) is None

    def test_skips_non_ready_status(self):
        """Test returning None when the media item status is not Ready."""
        items = [self._make_item(status="Processing")]
        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)
        assert find_matching_video(items, start, end) is None

    def test_skips_item_outside_time_window(self):
        """Test returning None when the media item dateTime falls outside the match window."""
        items = [self._make_item(date_time="2024-01-01T13:00:00Z")]
        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)
        assert find_matching_video(items, start, end) is None

    def test_returns_none_for_empty_list(self):
        """Test returning None when the media items list is empty."""
        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)
        assert find_matching_video([], start, end) is None

    def test_returns_first_match_when_multiple_candidates(self):
        """Test returning the first matching item when multiple items are within the window."""
        items = [
            self._make_item(file_id="mf-001", date_time="2024-01-01T12:00:00Z"),
            self._make_item(file_id="mf-002", date_time="2024-01-01T12:00:30Z"),
        ]
        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)
        descriptor, _ = find_matching_video(items, start, end, BUSINESS_ID)
        assert descriptor["id"] == "mf-001"

    def test_skips_item_missing_date_time(self):
        """Test returning None when the media item has no dateTime field."""
        items = [
            {"id": "mf-001", "mediaType": "Video", "status": "Ready"},
        ]
        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)
        assert find_matching_video(items, start, end) is None

    def test_skips_item_missing_id(self):
        """Test returning None when a matching media item has no id field."""
        items = [
            {"mediaType": "Video", "status": "Ready", "dateTime": "2024-01-01T12:00:00Z"},
        ]
        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)
        assert find_matching_video(items, start, end) is None

    def test_none_business_id_stored_as_none_in_descriptor(self):
        """Test storing None as business_id in the descriptor when no business_id is provided."""
        items = [self._make_item()]
        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)
        descriptor, _ = find_matching_video(items, start, end, business_id=None)
        assert descriptor["business_id"] is None

    def test_skips_item_with_unparseable_date_time_and_continues(self):
        """Test skipping item with unparseable dateTime and matching the next valid item."""
        items = [
            {
                "id": "mf-bad",
                "mediaType": "Video",
                "status": "Ready",
                "dateTime": "not-a-valid-date",
            },
            self._make_item(file_id="mf-good", date_time="2024-01-01T12:00:00Z"),
        ]
        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)
        result = find_matching_video(items, start, end, BUSINESS_ID)

        assert result is not None
        descriptor, _ = result
        assert descriptor["id"] == "mf-good"

    def test_returns_none_when_all_items_have_unparseable_dates(self):
        """Test returning None when catching ValueError for all items with invalid dateTime."""
        items = [
            {"id": "mf-1", "mediaType": "Video", "status": "Ready", "dateTime": "garbage"},
            {"id": "mf-2", "mediaType": "Video", "status": "Ready", "dateTime": "also-garbage"},
        ]
        start = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 1, 1, 12, 1, 0, tzinfo=timezone.utc)
        assert find_matching_video(items, start, end) is None


# ---------------------------------------------------------------------------
# download_video
# ---------------------------------------------------------------------------

class TestDownloadVideo:
    """Tests for download_video function."""

    def _make_descriptor(self, file_id="mf-001", business_id=None):
        return {
            "id": file_id,
            "business_id": str(business_id or BUSINESS_ID),
        }

    def test_returns_none_when_descriptor_missing_id(self):
        """Test returning None when the download descriptor has no id field."""
        assert download_video({"business_id": str(BUSINESS_ID)}) is None

    def test_returns_none_when_descriptor_missing_business_id(self):
        """Test returning None when the download descriptor has no business_id field."""
        assert download_video({"id": "mf-001"}) is None

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_successful_download_returns_file_path(self, mock_post, patched_session, tmp_path):
        """Test returning the local file path after successfully streaming video chunks."""
        mock_response = MagicMock()
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_response.status_code = 200
        mock_response.iter_content.return_value = [b"chunk1", b"chunk2"]
        mock_post.return_value = mock_response

        with patch("src.retrieval_interface_geotab.tempfile.mkdtemp", return_value=str(tmp_path)):
            result = download_video(self._make_descriptor())

        assert result is not None
        assert result.endswith("video.mp4")

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_returns_none_on_non_200_status(self, mock_post, patched_session):
        """Test returning None when the DownloadMediaFile API responds with a non-200 status."""
        mock_response = MagicMock()
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_response.status_code = 403
        mock_post.return_value = mock_response

        result = download_video(self._make_descriptor())
        assert result is None

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_returns_none_on_request_exception(self, mock_post, patched_session):
        """Test returning None when a network exception occurs during video download."""
        mock_post.side_effect = requests.exceptions.ConnectionError("network failure")
        result = download_video(self._make_descriptor())
        assert result is None

    def test_returns_none_when_session_resolution_fails(self):
        """Test returning None when session credential resolution raises an exception."""
        with patch(
            "src.retrieval_interface_geotab._get_cached_session",
            side_effect=Exception("Secret Manager unreachable"),
        ):
            result = download_video(self._make_descriptor())
        assert result is None


# ---------------------------------------------------------------------------
# request_video
# ---------------------------------------------------------------------------

class TestRequestVideo:
    """Tests for request_video function."""

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_success_returns_retrieval_id(self, mock_post, patched_session, mock_geotab_env):
        """Test returning retrieval_id and Requested status on a successful Add[MediaFile] call."""
        mock_post.return_value = _make_rpc_response(result="new-media-file-id-001")
        retrieval_id, lowres, status_code, message = request_video(
            "device-b1",
            "2024-01-01T12:00:00Z",
            "2024-01-01T12:01:00Z",
            BUSINESS_ID,
        )
        assert retrieval_id == "new-media-file-id-001"
        assert lowres is None
        assert status_code == 200
        assert message == "Requested"

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_solution_id_injected_into_entity(self, mock_post, patched_session, mock_geotab_env):
        """Test injecting an explicitly passed solution_id into the MediaFile entity."""
        mock_post.return_value = _make_rpc_response(result="mf-id")
        request_video(
            "device-b1",
            "2024-01-01T12:00:00Z",
            "2024-01-01T12:01:00Z",
            BUSINESS_ID,
            solution_id="explicit-sol-id",
        )
        _, kwargs = mock_post.call_args
        entity = kwargs["json"]["params"]["entity"]
        assert entity["solutionId"] == "explicit-sol-id"

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_solution_id_from_env_when_not_passed(self, mock_post, patched_session, mock_geotab_env):
        """Test falling back to the GEOTAB_SOLUTION_ID env var when solution_id is not passed."""
        mock_post.return_value = _make_rpc_response(result="mf-id")
        request_video(
            "device-b1",
            "2024-01-01T12:00:00Z",
            "2024-01-01T12:01:00Z",
            BUSINESS_ID,
        )
        _, kwargs = mock_post.call_args
        entity = kwargs["json"]["params"]["entity"]
        assert entity["solutionId"] == "sol-guid-0001"

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_no_solution_id_omits_field(self, mock_post, patched_session, monkeypatch):
        """Test omitting solutionId from the entity when neither param nor env var is set."""
        monkeypatch.setattr(geotab_module, "DEFAULT_SOLUTION_ID", None)
        mock_post.return_value = _make_rpc_response(result="mf-id")
        request_video(
            "device-b1",
            "2024-01-01T12:00:00Z",
            "2024-01-01T12:01:00Z",
            BUSINESS_ID,
        )
        _, kwargs = mock_post.call_args
        entity = kwargs["json"]["params"]["entity"]
        assert "solutionId" not in entity

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_api_error_returns_none_retrieval_id(self, mock_post, patched_session):
        """Test returning None retrieval_id and error message when the API raises a ValueError."""
        mock_post.return_value = _make_rpc_response(
            error={"code": -32002, "message": "Quota exceeded", "data": {"type": "QuotaException"}}
        )
        retrieval_id, lowres, status_code, message = request_video(
            "device-b1",
            "2024-01-01T12:00:00Z",
            "2024-01-01T12:01:00Z",
            BUSINESS_ID,
        )
        assert retrieval_id is None
        assert lowres is None
        assert status_code == 0
        assert "Quota exceeded" in message

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_request_exception_returns_none(self, mock_post, patched_session):
        """Test returning None retrieval_id when a network exception occurs."""
        mock_post.side_effect = requests.exceptions.ConnectionError("network down")
        retrieval_id, lowres, status_code, message = request_video(
            "device-b1",
            "2024-01-01T12:00:00Z",
            "2024-01-01T12:01:00Z",
            BUSINESS_ID,
        )
        assert retrieval_id is None
        assert status_code == 0
        assert "network down" in message

    def test_dry_run_returns_mock_ids(self, patched_session):
        """Test returning dry-run mock values without making any API calls."""
        retrieval_id, lowres, status_code, message = request_video(
            "device-b1",
            "2024-01-01T12:00:00Z",
            "2024-01-01T12:01:00Z",
            BUSINESS_ID,
            dry_run=True,
        )
        assert retrieval_id == "dry-run-mock-retrieval-id"
        assert lowres is None
        assert status_code == 200
        assert message == "dry-run"
        patched_session.assert_not_called()

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_entity_has_correct_fields(self, mock_post, patched_session, monkeypatch):
        """Test sending all required entity fields in the Add[MediaFile] RPC request."""
        monkeypatch.setattr(geotab_module, "DEFAULT_SOLUTION_ID", None)
        mock_post.return_value = _make_rpc_response(result="mf-id")
        request_video(
            "device-b1",
            "2024-01-01T12:00:00Z",
            "2024-01-01T12:01:00Z",
            BUSINESS_ID,
        )
        _, kwargs = mock_post.call_args
        entity = kwargs["json"]["params"]["entity"]
        assert entity["device"] == {"id": "device-b1"}
        assert entity["dateTime"] == "2024-01-01T12:00:00Z"
        assert entity["toDate"] == "2024-01-01T12:01:00Z"
        assert entity["mediaType"] == "Video"
        assert entity["status"] == "Requested"


# ---------------------------------------------------------------------------
# get_retrieval_media
# ---------------------------------------------------------------------------

class TestGetRetrievalMedia:
    """Tests for get_retrieval_media function."""

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_returns_list_with_descriptor_when_ready(self, mock_post, patched_session):
        """Test returning a list with the MediaFile and an attached download descriptor when status is Ready."""
        media_file = {
            "id": "mf-001",
            "status": "Ready",
            "mediaType": "Video",
            "dateTime": "2024-01-01T12:00:00Z",
        }
        mock_post.return_value = _make_rpc_response(result=[media_file])

        result = get_retrieval_media("mf-001", BUSINESS_ID)

        assert result is not None
        assert len(result) == 1
        assert result[0]["status"] == "Ready"
        descriptor = result[0]["_download_descriptor"]
        assert descriptor["id"] == "mf-001"
        assert descriptor["business_id"] == str(BUSINESS_ID)

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_returns_none_when_status_is_processing(self, mock_post, patched_session):
        """Test returning None when the MediaFile status is Processing."""
        media_file = {"id": "mf-001", "status": "Processing"}
        mock_post.return_value = _make_rpc_response(result=[media_file])
        assert get_retrieval_media("mf-001", BUSINESS_ID) is None

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_returns_none_when_status_is_requested(self, mock_post, patched_session):
        """Test returning None when the MediaFile status is Requested."""
        media_file = {"id": "mf-001", "status": "Requested"}
        mock_post.return_value = _make_rpc_response(result=[media_file])
        assert get_retrieval_media("mf-001", BUSINESS_ID) is None

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_returns_none_when_status_is_failed(self, mock_post, patched_session):
        """Test returning None when the MediaFile status is Failed."""
        media_file = {"id": "mf-001", "status": "Failed"}
        mock_post.return_value = _make_rpc_response(result=[media_file])
        assert get_retrieval_media("mf-001", BUSINESS_ID) is None

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_returns_none_when_no_result(self, mock_post, patched_session):
        """Test returning None when the API returns no MediaFile record for the given id."""
        mock_post.return_value = _make_rpc_response(result=None)
        assert get_retrieval_media("mf-001", BUSINESS_ID) is None

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_returns_none_on_api_error(self, mock_post, patched_session):
        """Test returning None when the Get[MediaFile] call raises an API error."""
        mock_post.return_value = _make_rpc_response(
            error={"code": -1, "message": "Internal error", "data": {"type": "InternalError"}}
        )
        assert get_retrieval_media("mf-001", BUSINESS_ID) is None

    @patch("src.retrieval_interface_geotab.requests.post")
    def test_handles_single_dict_result_not_in_list(self, mock_post, patched_session):
        """Test handling a single dict result returned by the API instead of a list."""
        media_file = {"id": "mf-001", "status": "Ready", "mediaType": "Video"}
        mock_post.return_value = _make_rpc_response(result=media_file)

        result = get_retrieval_media("mf-001", BUSINESS_ID)
        assert result is not None
        assert result[0]["_download_descriptor"]["id"] == "mf-001"
