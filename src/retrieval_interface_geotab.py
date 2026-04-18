import json
import os
import requests
import tempfile
import uuid
from datetime import datetime, timezone, timedelta
from typing import Optional, Tuple, Dict, List, Iterable
import logging
from google.cloud import secretmanager

from src.db import get_business_name


# API Configuration
HTTP_TIMEOUT = 30
HTTP_CODE_SUCCESS = 200

# Secret Manager Configuration
# Secret value must be a JSON string: {"database": "...", "userName": "...", "password": "..."}
# Optionally also include "solutionId" to override the GEOTAB_SOLUTION_ID env var per business.
DEPLOYMENT_TYPE = os.environ.get("ENVIRONMENT", "development")
SECRET_NAME_PREFIX = (
    f"projects/1047555208845/secrets/{DEPLOYMENT_TYPE}-geotab-credentials-"
)

# SolutionId namespaces Add[MediaFile] records per integration.
# Override per-call via request_video(solution_id=...) or set GEOTAB_SOLUTION_ID env var.
DEFAULT_SOLUTION_ID: Optional[str] = os.environ.get("GEOTAB_SOLUTION_ID")

# MyGeotab JSON-RPC endpoint
# NOTE: After Authenticate, the response may redirect to a different server hostname.
#       Always use the server returned by Authenticate for subsequent calls.
DEFAULT_GEOTAB_SERVER = "my.geotab.com"
GEOTAB_API_PATH = "/apiv1"

# Tolerance windows for media matching
REQUEST_TOLERANCE = timedelta(seconds=2)
MATCH_TOLERANCE = timedelta(seconds=1)

# Session cache: maps str(business_id) -> {credentials, server, expires_at}
# MyGeotab sessions expire after 14 days of inactivity; we refresh after 13 to avoid edge cases.
_SESSION_CACHE: Dict[str, dict] = {}
SESSION_MAX_AGE = timedelta(days=13)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Low-level JSON-RPC helper
# ---------------------------------------------------------------------------

def _geotab_rpc(server: str, method: str, params: dict, credentials: Optional[dict] = None) -> object:
    """Send a single MyGeotab JSON-RPC 2.0 request and return the result.

    MyGeotab uses POST with a JSON body structured as:
        {"method": "<Method>", "params": {"typeName": ..., "credentials": {...}, ...}}

    Args:
        server: MyGeotab server hostname (e.g. "my.geotab.com" or "my3.geotab.com")
        method: API method name (e.g. "Get", "Add", "Authenticate", "DownloadMediaFile")
        params: Method-specific parameters dict (credentials injected here if provided)
        credentials: Session credentials dict {database, userName, sessionId}, or None
                     when calling Authenticate (which doesn't require existing credentials)

    Returns:
        The "result" field from the JSON-RPC response (type varies by method).

    Raises:
        requests.HTTPError: On non-200 HTTP status.
        ValueError: On a JSON-RPC error response (includes the error code and message).
    """
    if credentials:
        params = {**params, "credentials": credentials}

    url = f"https://{server}{GEOTAB_API_PATH}"
    response = requests.post(url, json={"method": method, "params": params}, timeout=HTTP_TIMEOUT)
    response.raise_for_status()

    body = response.json()
    if "error" in body:
        error = body["error"]
        error_type = error.get("data", {}).get("type", "")
        raise ValueError(
            f"MyGeotab API error [{error.get('code')}] {error_type}: {error.get('message')}"
        )

    return body.get("result")


# ---------------------------------------------------------------------------
# Authentication & session management
# ---------------------------------------------------------------------------

def _authenticate(database: str, user_name: str, password: str) -> Tuple[dict, str]:
    """Authenticate to MyGeotab and return (credentials, server).

    MyGeotab may redirect the client to a different server after the initial
    Authenticate call (the "path" field in the response).  When that happens
    we must re-authenticate against the real server to obtain a valid session.

    Args:
        database: MyGeotab database name
        user_name: MyGeotab login username
        password: MyGeotab login password

    Returns:
        Tuple of (credentials_dict, server_hostname) where credentials_dict
        contains {database, userName, sessionId} ready for subsequent calls.

    Raises:
        ValueError: If authentication fails or no sessionId is returned.
    """
    auth_params = {"database": database, "userName": user_name, "password": password}

    # First attempt: always start against the default global server
    result = _geotab_rpc(DEFAULT_GEOTAB_SERVER, "Authenticate", auth_params)

    credentials = result.get("credentials", {})
    server = result.get("path") or DEFAULT_GEOTAB_SERVER

    # If MyGeotab redirects to a different server, re-authenticate there
    if server != DEFAULT_GEOTAB_SERVER:
        result = _geotab_rpc(server, "Authenticate", auth_params)
        credentials = result.get("credentials", {})
        # The real server might itself respond with yet another path; respect it
        server = result.get("path") or server

    if not credentials.get("sessionId"):
        raise ValueError(
            f"Authentication failed for database={database}: no sessionId in response"
        )

    logger.info(f"Authenticated to MyGeotab database={database} on server={server}")
    return credentials, server


def _resolve_business_name(business_id: uuid.UUID) -> str:
    """Look up the business name from the database.

    Raises:
        ValueError: If the business name cannot be resolved.
    """
    name = get_business_name(business_id)
    if not name:
        raise ValueError(
            f"Could not resolve business_name for business_id={business_id}"
        )
    return name


def get_api_token(business_name: str) -> str:
    """Fetch the Geotab credentials JSON from Google Cloud Secret Manager.

    The secret value must be a JSON string with keys:
        database, userName, password

    Args:
        business_name: The business name used to construct the secret path.

    Returns:
        Raw JSON string from Secret Manager.

    Raises:
        Exception: If the secret cannot be retrieved.
    """
    secret_name = f"{SECRET_NAME_PREFIX}{business_name}"
    try:
        client = secretmanager.SecretManagerServiceClient()
        response = client.access_secret_version(name=f"{secret_name}/versions/latest")
        return response.payload.data.decode("UTF-8")
    except Exception as e:
        logger.error(f"Failed to fetch Geotab credentials from Secret Manager: {e}")
        raise


def _get_cached_session(business_id: uuid.UUID) -> Tuple[dict, str]:
    """Return (credentials, server) for *business_id*, authenticating if needed.

    The session is cached in memory and refreshed when it is older than
    SESSION_MAX_AGE (13 days, conservative vs the 14-day MyGeotab limit).
    """
    bid_str = str(business_id)
    cached = _SESSION_CACHE.get(bid_str)

    if cached and cached["expires_at"] > datetime.now(timezone.utc):
        return cached["credentials"], cached["server"]

    # (Re-)authenticate: fetch credentials from Secret Manager and log in
    business_name = _resolve_business_name(business_id)
    raw_json = get_api_token(business_name)
    raw = json.loads(raw_json)

    credentials, server = _authenticate(
        database=raw["database"],
        user_name=raw["userName"],
        password=raw["password"],
    )

    _SESSION_CACHE[bid_str] = {
        "credentials": credentials,
        "server": server,
        "expires_at": datetime.now(timezone.utc) + SESSION_MAX_AGE,
    }
    return credentials, server


def _retry_with_reauth(business_id: uuid.UUID, exc: Exception) -> Optional[Tuple[dict, str]]:
    """If *exc* looks like a session-expiry error, clear the cache and re-auth.

    Returns new (credentials, server) on success, or None if the error is not
    session-related.
    """
    msg = str(exc)
    if "InvalidUserException" in msg or "NotAuthenticatedException" in msg or "InvalidCredentialsException" in msg:
        logger.warning(
            f"Session expired or invalid for business_id={business_id}, re-authenticating"
        )
        _SESSION_CACHE.pop(str(business_id), None)
        return _get_cached_session(business_id)
    return None


# ---------------------------------------------------------------------------
# Fleet / device listing
# ---------------------------------------------------------------------------

def get_fleet_vehicles(business_id: uuid.UUID) -> List[dict]:
    """Fetch all devices (vehicles) from MyGeotab for a business.

    MyGeotab does not use cursor-based pagination for Get[Device]; all results
    are returned in a single response.

    Returns:
        List of Device dicts, each containing at least 'id' and 'name'.
    """
    credentials, server = _get_cached_session(business_id)

    try:
        devices = _geotab_rpc(server, "Get", {"typeName": "Device"}, credentials)
    except Exception as e:
        logger.error(f"Failed to fetch Geotab devices: {e}")
        return []

    devices = devices or []
    logger.info(f"Retrieved {len(devices)} devices from MyGeotab")
    return devices


# ---------------------------------------------------------------------------
# Media metadata retrieval
# ---------------------------------------------------------------------------

def request_media_metadata(
    vehicle_id: str,
    start_time: datetime,
    end_time: datetime,
    business_id: uuid.UUID,
) -> Optional[List[Dict]]:
    """Query MyGeotab for MediaFile records for a device within a time window.

    The search window is expanded by REQUEST_TOLERANCE (±2 s) on each side
    so that find_matching_video() can apply MATCH_TOLERANCE without missing
    clips that start just outside the exact requested window.

    Handles session expiry transparently: if the API returns an auth error,
    the cache is cleared and the call is retried once with a fresh session.

    Args:
        vehicle_id: MyGeotab Device ID (the 'id' field from Get[Device])
        start_time: Start of the target clip window (UTC-aware datetime)
        end_time: End of the target clip window (UTC-aware datetime)
        business_id: UUID of the business (used to look up session credentials)

    Returns:
        List of MediaFile dicts (each has 'id', 'dateTime', 'mediaType', 'status',
        'device', etc.), or None if no results or on failure.
    """
    credentials, server = _get_cached_session(business_id)

    search = {
        "deviceSearch": {"id": vehicle_id},
        "fromDate": format_iso_datetime(start_time - REQUEST_TOLERANCE),
        "toDate": format_iso_datetime(end_time + REQUEST_TOLERANCE),
    }

    try:
        result = _geotab_rpc(
            server, "Get", {"typeName": "MediaFile", "search": search}, credentials
        )
    except ValueError as exc:
        new_session = _retry_with_reauth(business_id, exc)
        if new_session:
            credentials, server = new_session
            try:
                result = _geotab_rpc(
                    server, "Get", {"typeName": "MediaFile", "search": search}, credentials
                )
            except Exception as retry_exc:
                logger.error(f"Retry after re-auth failed: {retry_exc}")
                return None
        else:
            logger.error(f"Failed to fetch Geotab media metadata: {exc}")
            return None
    except Exception as exc:
        logger.error(f"Failed to fetch Geotab media metadata: {exc}")
        return None

    if not result:
        logger.info("No MediaFile records found for device in requested time window")
        return None

    return result


# ---------------------------------------------------------------------------
# Video matching
# ---------------------------------------------------------------------------

def find_matching_video(
    media_items: Iterable[Dict],
    start_ref: datetime,
    end_ref: datetime,
    business_id: Optional[uuid.UUID] = None,
) -> Optional[Tuple]:
    """Select the first matching video MediaFile near the requested time window.

    Filters for mediaType "Video" and status "Ready".  A MediaFile is
    considered a match if its 'dateTime' falls within
    [start_ref - MATCH_TOLERANCE, end_ref + MATCH_TOLERANCE].

    Args:
        media_items: Iterable of MediaFile dicts from request_media_metadata()
        start_ref: Target clip start time (UTC-aware datetime)
        end_ref: Target clip end time (UTC-aware datetime)
        business_id: UUID of the business; included in the download descriptor
                     so download_video() can resolve credentials without an
                     extra parameter

    Returns:
        Tuple of (download_descriptor, available_at_str) on a match, or None.
        download_descriptor is a dict with 'id' and 'business_id' for download_video().
    """
    window_start = start_ref - MATCH_TOLERANCE
    window_end = end_ref + MATCH_TOLERANCE

    for idx, item in enumerate(media_items):
        if item.get("mediaType") != "Video":
            continue

        date_str = item.get("dateTime")
        if not date_str:
            logger.warning(f"Media item #{idx} has no 'dateTime' field, skipping")
            continue

        try:
            item_dt = parse_iso_datetime(date_str)
        except ValueError as e:
            logger.error(f"Error parsing dateTime for media item #{idx}: {e}")
            continue

        if not (window_start <= item_dt <= window_end):
            continue

        status = item.get("status")
        if status != "Ready":
            logger.debug(f"Media item #{idx} id={item.get('id')} status={status}, skipping (not Ready)")
            continue

        media_file_id = item.get("id")
        if not media_file_id:
            logger.error(f"Media item #{idx} has no 'id' field, skipping")
            continue

        download_descriptor = {
            "id": media_file_id,
            "business_id": str(business_id) if business_id else None,
        }
        available_at = item.get("dateTime")
        return (download_descriptor, available_at)

    return None


# ---------------------------------------------------------------------------
# Video download
# ---------------------------------------------------------------------------

def download_video(download_descriptor: dict) -> Optional[str]:
    """Download a Geotab MediaFile to a system temporary directory.

    Geotab requires an authenticated DownloadMediaFile API call to retrieve
    footage, so the descriptor carries the media file ID and business ID
    rather than a plain download URL.

    download_descriptor must contain:
        id          — MediaFile database ID
        business_id — str(UUID) used to resolve session credentials

    This dict is produced by find_matching_video() and get_retrieval_media().

    Returns:
        Path to the downloaded temp file on success, or None on failure.
        The caller is responsible for cleaning up the temp file and its parent
        directory when done.
    """
    media_file_id = download_descriptor.get("id")
    business_id_str = download_descriptor.get("business_id")

    if not media_file_id:
        logger.error("download_video: descriptor missing 'id'")
        return None
    if not business_id_str:
        logger.error("download_video: descriptor missing 'business_id'")
        return None

    try:
        business_id = uuid.UUID(business_id_str)
        credentials, server = _get_cached_session(business_id)
    except Exception as e:
        logger.error(f"download_video: session resolution failed for business_id={business_id_str}: {e}")
        return None

    api_url = f"https://{server}{GEOTAB_API_PATH}"
    payload = {
        "method": "DownloadMediaFile",
        "params": {
            "id": media_file_id,
            "credentials": credentials,
        },
    }

    try:
        tmp_dir = tempfile.mkdtemp()
        tmp_file = os.path.join(tmp_dir, "video.mp4")

        with requests.post(api_url, json=payload, stream=True, timeout=HTTP_TIMEOUT) as response:
            if response.status_code != HTTP_CODE_SUCCESS:
                logger.error(
                    f"Geotab DownloadMediaFile failed ({response.status_code}) "
                    f"for id={media_file_id}"
                )
                return None
            with open(tmp_file, "wb") as f:
                for chunk in response.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)

        return tmp_file

    except Exception as exc:
        logger.error(f"Download error for media_file_id={media_file_id}: {exc}")
        return None


# ---------------------------------------------------------------------------
# Async video retrieval request (for offline / not-yet-uploaded footage)
# ---------------------------------------------------------------------------

def request_video(
    vehicle_id: str,
    start_time: str,
    end_time: str,
    business_id: uuid.UUID,
    dry_run: bool = False,
    solution_id: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str], int, str]:
    """Request async video retrieval from a Geotab device.

    In MyGeotab, async retrieval is done via Add[MediaFile] with status
    "Requested".  The device queues the upload and sets status to "Ready" when
    it reconnects.  Poll get_retrieval_media() to check progress.

    Geotab has no separate low-res stream, so the second element of the return
    tuple is always None.

    Args:
        vehicle_id: MyGeotab Device ID
        start_time: ISO format UTC datetime string (RFC 3339 / 'Z' suffix OK)
        end_time: ISO format UTC datetime string
        business_id: UUID of the business
        dry_run: If True, skip the API call and return a mock response
        solution_id: Geotab SolutionId GUID that namespaces the MediaFile record
                     under this integration.  Falls back to GEOTAB_SOLUTION_ID
                     env var, then omitted if neither is set.

    Returns:
        Tuple of (retrieval_id, None, status_code, status_message)
        retrieval_id is the new MediaFile ID on success, None on failure.
    """
    if dry_run:
        return ("dry-run-mock-retrieval-id", None, HTTP_CODE_SUCCESS, "dry-run")

    credentials, server = _get_cached_session(business_id)

    effective_solution_id = solution_id or DEFAULT_SOLUTION_ID

    entity: Dict = {
        "device": {"id": vehicle_id},
        "dateTime": start_time,
        "toDate": end_time,
        "mediaType": "Video",
        # "Requested" triggers the device to queue the upload
        "status": "Requested",
    }
    if effective_solution_id:
        entity["solutionId"] = effective_solution_id

    add_params = {
        "typeName": "MediaFile",
        "entity": entity,
    }

    try:
        media_file_id = _geotab_rpc(server, "Add", add_params, credentials)
        logger.info(
            f"Geotab video retrieval requested: vehicle={vehicle_id}, "
            f"start={start_time}, end={end_time}, mediaFileId={media_file_id}"
        )
        return (str(media_file_id), None, HTTP_CODE_SUCCESS, "Requested")
    except ValueError as exc:
        logger.error(f"Geotab Add[MediaFile] failed: {exc}")
        return (None, None, 0, str(exc))
    except requests.exceptions.RequestException as exc:
        logger.error(f"Geotab Add[MediaFile] request error: {exc}")
        return (None, None, 0, str(exc))


# ---------------------------------------------------------------------------
# Retrieval status polling
# ---------------------------------------------------------------------------

def get_retrieval_media(
    retrieval_id: str, business_id: uuid.UUID
) -> Optional[List[Dict]]:
    """Poll MyGeotab for the status of a previously requested MediaFile.

    MyGeotab MediaFile status lifecycle:
        Requested → Processing → Ready  (or Failed on device error)

    Returns data only when status is "Ready".  The caller should poll
    periodically and handle the None-until-ready pattern.

    Args:
        retrieval_id: The MediaFile database ID returned by request_video().
        business_id: UUID of the business.

    Returns:
        List containing the single MediaFile dict when status is "Ready",
        or None if not ready, failed, or on API error.
    """
    credentials, server = _get_cached_session(business_id)

    try:
        result = _geotab_rpc(
            server,
            "Get",
            {"typeName": "MediaFile", "search": {"id": retrieval_id}},
            credentials,
        )
    except Exception as exc:
        logger.error(f"Geotab Get[MediaFile] failed for id={retrieval_id}: {exc}")
        return None

    if not result:
        logger.info(f"No MediaFile found for id={retrieval_id}")
        return None

    media_file = result[0] if isinstance(result, list) else result
    status = media_file.get("status")

    if status == "Ready":
        # Augment with a pre-built download_descriptor so callers don't have to
        # reconstruct it — download_video() consumes this directly.
        media_file["_download_descriptor"] = {
            "id": media_file.get("id"),
            "business_id": str(business_id),
        }
        return [media_file]
    if status == "Failed":
        logger.error(f"MediaFile id={retrieval_id} status=Failed")
        return None

    # Requested or Processing — not yet available
    logger.debug(f"MediaFile id={retrieval_id} status={status}, not yet ready")
    return None


# ---------------------------------------------------------------------------
# Datetime utilities
# ---------------------------------------------------------------------------

def parse_iso_datetime(dt_str: str) -> datetime:
    """Parse ISO format datetime string to a UTC-aware datetime object."""
    if not isinstance(dt_str, str):
        raise ValueError(f"Expected string, got {type(dt_str)}")

    # Normalise 'Z' suffix to '+00:00' for strptime %z
    if dt_str.endswith("Z"):
        dt_str = dt_str[:-1] + "+00:00"

    # Attempt formats with explicit timezone
    for fmt in [
        "%Y-%m-%dT%H:%M:%S.%f%z",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%d %H:%M:%S.%f%z",
        "%Y-%m-%d %H:%M:%S%z",
    ]:
        try:
            return datetime.strptime(dt_str, fmt)
        except ValueError:
            continue

    # Attempt formats without timezone (assume UTC)
    for fmt in [
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S.%f",
        "%Y-%m-%d %H:%M:%S",
    ]:
        try:
            return datetime.strptime(dt_str, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue

    raise ValueError(f"Unable to parse datetime string: {dt_str!r}")


def format_iso_datetime(dt: datetime) -> str:
    """Format a datetime to ISO 8601 UTC string (YYYY-MM-DDTHH:MM:SSZ)."""
    if dt.tzinfo is None:
        utc_dt = dt.replace(tzinfo=timezone.utc)
    else:
        utc_dt = dt.astimezone(timezone.utc)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def datetime_to_iso_utc(dt: datetime) -> str:
    """Convert datetime to ISO UTC string, rounded to the nearest second."""
    if dt.tzinfo is None:
        utc_dt = dt
    else:
        utc_dt = dt.astimezone(timezone.utc)
    rounded = (utc_dt + timedelta(seconds=0.5)).replace(microsecond=0)
    return rounded.strftime("%Y-%m-%dT%H:%M:%SZ")
