import json
import os
import requests
import tempfile
import time
import uuid
from datetime import datetime, timezone, timedelta
from typing import Dict, Iterable, List, Optional, Tuple

import logging
from google.cloud import secretmanager

import src.metrics as metrics

from src.providers._utils import (
    _resolve_business_name,
    parse_iso_datetime,
    format_iso_datetime,
    datetime_to_iso_utc,
)

# API Configuration
HTTP_TIMEOUT = 30
HTTP_CODE_SUCCESS = 200

# Secret Manager
DEPLOYMENT_TYPE = os.environ.get("ENVIRONMENT", "development")
SECRET_NAME_PREFIX = (
    f"projects/1047555208845/secrets/{DEPLOYMENT_TYPE}-geotab-credentials-"
)

# SolutionId namespaces Add[MediaFile] records per integration
DEFAULT_SOLUTION_ID: Optional[str] = os.environ.get("GEOTAB_SOLUTION_ID")

# MyGeotab JSON-RPC endpoint
DEFAULT_GEOTAB_SERVER = "my.geotab.com"
GEOTAB_API_PATH = "/apiv1"

# Tolerance windows for media matching
REQUEST_TOLERANCE = timedelta(seconds=2)
MATCH_TOLERANCE = timedelta(seconds=1)

# Session cache: str(business_id) -> {credentials, server, expires_at}
_SESSION_CACHE: Dict[str, dict] = {}
SESSION_MAX_AGE = timedelta(days=13)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# JSON-RPC helper
# ---------------------------------------------------------------------------

def _geotab_rpc(server: str, method: str, params: dict, credentials: Optional[dict] = None) -> object:
    """Send a single MyGeotab JSON-RPC request and return the result field.

    Raises:
        requests.HTTPError: On non-200 HTTP status.
        ValueError: On a JSON-RPC error response.
    """
    if credentials:
        params = {**params, "credentials": credentials}

    response = requests.post(
        f"https://{server}{GEOTAB_API_PATH}",
        json={"method": method, "params": params},
        timeout=HTTP_TIMEOUT,
    )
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
    """Authenticate to MyGeotab, following server redirects if needed."""
    auth_params = {"database": database, "userName": user_name, "password": password}

    result = _geotab_rpc(DEFAULT_GEOTAB_SERVER, "Authenticate", auth_params)
    credentials = result.get("credentials", {})
    server = result.get("path") or DEFAULT_GEOTAB_SERVER

    if server != DEFAULT_GEOTAB_SERVER:
        result = _geotab_rpc(server, "Authenticate", auth_params)
        credentials = result.get("credentials", {})
        server = result.get("path") or server

    if not credentials.get("sessionId"):
        raise ValueError(f"Authentication failed for database={database}: no sessionId")

    logger.info(f"Authenticated to MyGeotab database={database} on server={server}")
    return credentials, server


def get_api_token(business_name: str) -> str:
    """Fetch GeoTab credentials JSON from Google Cloud Secret Manager."""
    secret_name = f"{SECRET_NAME_PREFIX}{business_name}"
    try:
        client = secretmanager.SecretManagerServiceClient()
        response = client.access_secret_version(name=f"{secret_name}/versions/latest")
        return response.payload.data.decode("UTF-8")
    except Exception as e:
        logger.error(f"Failed to fetch GeoTab credentials from Secret Manager: {e}")
        raise


def _get_cached_session(business_id: uuid.UUID) -> Tuple[dict, str]:
    """Return (credentials, server), authenticating or re-authenticating as needed."""
    bid_str = str(business_id)
    cached = _SESSION_CACHE.get(bid_str)

    if cached and cached["expires_at"] > datetime.now(timezone.utc):
        return cached["credentials"], cached["server"]

    raw = json.loads(get_api_token(_resolve_business_name(business_id)))
    credentials, server = _authenticate(raw["database"], raw["userName"], raw["password"])

    _SESSION_CACHE[bid_str] = {
        "credentials": credentials,
        "server": server,
        "expires_at": datetime.now(timezone.utc) + SESSION_MAX_AGE,
    }
    return credentials, server


def _retry_with_reauth(business_id: uuid.UUID, exc: Exception) -> Optional[Tuple[dict, str]]:
    """Clear session cache and re-auth if exc looks like a session-expiry error."""
    msg = str(exc)
    if any(e in msg for e in ("InvalidUserException", "NotAuthenticatedException", "InvalidCredentialsException")):
        logger.warning(f"Session expired for business_id={business_id}, re-authenticating")
        _SESSION_CACHE.pop(str(business_id), None)
        return _get_cached_session(business_id)
    return None


# ---------------------------------------------------------------------------
# Fleet
# ---------------------------------------------------------------------------

def get_fleet_vehicles(business_id: uuid.UUID) -> List[dict]:
    """Fetch all devices (vehicles) from MyGeotab. Returns a single-page result."""
    credentials, server = _get_cached_session(business_id)
    time_start = time.time()
    try:
        devices = _geotab_rpc(server, "Get", {"typeName": "Device"}, credentials) or []
        metrics.provider_request("geotab", "get_fleet_vehicles", "success", time.time() - time_start)
    except Exception as e:
        logger.error(f"Failed to fetch GeoTab devices: {e}")
        metrics.provider_request("geotab", "get_fleet_vehicles", "failed", time.time() - time_start)
        return []
    logger.info(f"Retrieved {len(devices)} devices from MyGeotab")
    return devices


# ---------------------------------------------------------------------------
# Media metadata
# ---------------------------------------------------------------------------

def request_media_metadata(
    vehicle_id: str,
    start_time: datetime,
    end_time: datetime,
    business_id: uuid.UUID,
) -> Optional[List[Dict]]:
    """Query MyGeotab for MediaFile records for a device within a time window.

    Search window is expanded by REQUEST_TOLERANCE on each side.
    Handles session expiry transparently with one retry.
    """
    credentials, server = _get_cached_session(business_id)
    search = {
        "deviceSearch": {"id": vehicle_id},
        "fromDate": format_iso_datetime(start_time - REQUEST_TOLERANCE),
        "toDate": format_iso_datetime(end_time + REQUEST_TOLERANCE),
    }

    try:
        result = _geotab_rpc(server, "Get", {"typeName": "MediaFile", "search": search}, credentials)
    except ValueError as exc:
        new_session = _retry_with_reauth(business_id, exc)
        if new_session:
            credentials, server = new_session
            try:
                result = _geotab_rpc(server, "Get", {"typeName": "MediaFile", "search": search}, credentials)
            except Exception as retry_exc:
                logger.error(f"GeoTab retry after re-auth failed: {retry_exc}")
                return None
        else:
            logger.error(f"Failed to fetch GeoTab media metadata: {exc}")
            return None
    except Exception as exc:
        logger.error(f"Failed to fetch GeoTab media metadata: {exc}")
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
    """Select the first Ready Video MediaFile within the time window.

    Returns:
        (download_descriptor, available_at) or None.
        download_descriptor is {id, business_id} consumed by download_video().
    """
    window_start = start_ref - MATCH_TOLERANCE
    window_end = end_ref + MATCH_TOLERANCE

    for idx, item in enumerate(media_items):
        if item.get("mediaType") != "Video":
            continue

        date_str = item.get("dateTime")
        if not date_str:
            logger.warning(f"GeoTab media item #{idx} has no dateTime, skipping")
            continue

        try:
            item_dt = parse_iso_datetime(date_str)
        except ValueError as e:
            logger.error(f"GeoTab media item #{idx} dateTime parse error: {e}")
            continue

        if not (window_start <= item_dt <= window_end):
            continue

        if item.get("status") != "Ready":
            logger.debug(f"GeoTab media item #{idx} status={item.get('status')}, skipping")
            continue

        media_file_id = item.get("id")
        if not media_file_id:
            logger.error(f"GeoTab media item #{idx} has no id, skipping")
            continue

        return (
            {"id": media_file_id, "business_id": str(business_id) if business_id else None},
            item.get("dateTime"),
        )

    return None


# ---------------------------------------------------------------------------
# Video download
# ---------------------------------------------------------------------------

def download_video(download_descriptor: dict) -> Optional[str]:
    """Download a GeoTab MediaFile via authenticated DownloadMediaFile API.

    download_descriptor must contain 'id' and 'business_id' (as produced by
    find_matching_video or get_retrieval_media).

    Returns local file path or None on failure.
    """
    media_file_id = download_descriptor.get("id")
    business_id_str = download_descriptor.get("business_id")

    if not media_file_id:
        logger.error("GeoTab download_video: descriptor missing 'id'")
        return None
    if not business_id_str:
        logger.error("GeoTab download_video: descriptor missing 'business_id'")
        return None

    try:
        credentials, server = _get_cached_session(uuid.UUID(business_id_str))
    except Exception as e:
        logger.error(f"GeoTab download_video: session resolution failed: {e}")
        return None

    payload = {
        "method": "DownloadMediaFile",
        "params": {"id": media_file_id, "credentials": credentials},
    }

    time_start = time.time()
    try:
        tmp_dir = tempfile.mkdtemp()
        tmp_file = os.path.join(tmp_dir, "video.mp4")

        with requests.post(
            f"https://{server}{GEOTAB_API_PATH}", json=payload, stream=True, timeout=HTTP_TIMEOUT
        ) as response:
            if response.status_code != HTTP_CODE_SUCCESS:
                logger.error(f"GeoTab DownloadMediaFile failed ({response.status_code}) for id={media_file_id}")
                metrics.provider_request("geotab", "download_video", "failed", time.time() - time_start)
                return None
            with open(tmp_file, "wb") as f:
                for chunk in response.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
        metrics.provider_request("geotab", "download_video", "success", time.time() - time_start)
        return tmp_file

    except Exception as exc:
        logger.error(f"GeoTab download error for media_file_id={media_file_id}: {exc}")
        metrics.provider_request("geotab", "download_video", "failed", time.time() - time_start)
        return None


# ---------------------------------------------------------------------------
# Async video retrieval
# ---------------------------------------------------------------------------

def request_video(
    vehicle_id: str,
    start_time: str,
    end_time: str,
    business_id: uuid.UUID,
    dry_run: bool = False,
    solution_id: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str], int, str]:
    """Request async video retrieval via Add[MediaFile] with status "Requested".

    Returns:
        (media_file_id, None, status_code, status_message)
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
        "status": "Requested",
    }
    if effective_solution_id:
        entity["solutionId"] = effective_solution_id

    time_start = time.time()
    try:
        media_file_id = _geotab_rpc(
            server, "Add", {"typeName": "MediaFile", "entity": entity}, credentials
        )
        logger.info(
            f"GeoTab video retrieval requested: vehicle={vehicle_id}, "
            f"start={start_time}, end={end_time}, mediaFileId={media_file_id}"
        )
        metrics.provider_request("geotab", "request_video", "success", time.time() - time_start)
        return (str(media_file_id), None, HTTP_CODE_SUCCESS, "Requested")
    except ValueError as exc:
        logger.error(f"GeoTab Add[MediaFile] failed: {exc}")
        metrics.provider_request("geotab", "request_video", "failed", time.time() - time_start)
        return (None, None, 0, str(exc))
    except requests.exceptions.RequestException as exc:
        logger.error(f"GeoTab Add[MediaFile] request error: {exc}")
        metrics.provider_request("geotab", "request_video", "failed", time.time() - time_start)
        return (None, None, 0, str(exc))


# ---------------------------------------------------------------------------
# Retrieval status polling
# ---------------------------------------------------------------------------

def get_retrieval_media(
    retrieval_id: str, business_id: uuid.UUID
) -> Optional[List[Dict]]:
    """Poll MyGeotab for a MediaFile's status. Returns [media_file_dict] when Ready, else None."""
    credentials, server = _get_cached_session(business_id)

    time_start = time.time()
    try:
        result = _geotab_rpc(
            server,
            "Get",
            {"typeName": "MediaFile", "search": {"id": retrieval_id}},
            credentials,
        )
        metrics.provider_request("geotab", "get_retrieval_media", "success", time.time() - time_start)
    except Exception as exc:
        logger.error(f"GeoTab Get[MediaFile] failed for id={retrieval_id}: {exc}")
        metrics.provider_request("geotab", "get_retrieval_media", "failed", time.time() - time_start)
        return None

    if not result:
        logger.info(f"No MediaFile found for id={retrieval_id}")
        return None

    media_file = result[0] if isinstance(result, list) else result
    status = media_file.get("status")

    if status == "Ready":
        media_file["_download_descriptor"] = {
            "id": media_file.get("id"),
            "business_id": str(business_id),
        }
        return [media_file]

    if status == "Failed":
        logger.error(f"GeoTab MediaFile id={retrieval_id} status=Failed")
        return None

    logger.debug(f"GeoTab MediaFile id={retrieval_id} status={status}, not yet ready")
    return None
