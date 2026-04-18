import math
import os
import requests
import tempfile
import uuid
from datetime import datetime, timezone
from typing import Optional, Tuple, Dict, List
import logging
from google.cloud import secretmanager

from src.db import get_business_name

# API Configuration
HTTP_TIMEOUT = 30
HTTP_CODE_SUCCESS = 200
HTTP_CODE_CREATED = 201
HTTP_CODE_TOO_MANY_REQUESTS = 429

# Secret Manager Configuration
DEPLOYMENT_TYPE = os.environ.get("ENVIRONMENT", "development")
SECRET_NAME_PREFIX = (
    f"projects/1047555208845/secrets/{DEPLOYMENT_TYPE}-motive-api-key-"
)

# API URLs
BASE_URL = "https://api.gomotive.com/v1"
VIDEO_RECALL_URL = f"{BASE_URL}/video_recall_requests"

# Duration constraints: regular recall must be one of these values (minutes)
REGULAR_DURATIONS = [1, 2, 3]

# Cache API tokens per business at module level
_API_TOKEN_CACHE: Dict[str, str] = {}

logger = logging.getLogger(__name__)


def _resolve_business_name(business_id: uuid.UUID) -> str:
    """Look up the business name from the database and return it.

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
    """
    Fetch the Motive API token from Google Cloud Secret Manager.

    Args:
        business_name: The business name used to construct the secret path.

    Returns:
        The API token as a string.

    Raises:
        Exception: If the secret cannot be retrieved.
    """
    secret_name = f"{SECRET_NAME_PREFIX}{business_name}"
    try:
        client = secretmanager.SecretManagerServiceClient()
        response = client.access_secret_version(name=f"{secret_name}/versions/latest")
        return response.payload.data.decode("UTF-8")
    except Exception as e:
        logger.error(f"Failed to fetch Motive API token from Secret Manager: {e}")
        raise


def _get_cached_api_token(business_id: uuid.UUID) -> str:
    """Get the API token for *business_id*, fetching from Secret Manager if not
    already cached."""
    bid_str = str(business_id)
    if bid_str not in _API_TOKEN_CACHE:
        business_name = _resolve_business_name(business_id)
        _API_TOKEN_CACHE[bid_str] = get_api_token(business_name)
    return _API_TOKEN_CACHE[bid_str]


def _make_headers(business_id: uuid.UUID) -> dict:
    return {"X-Api-Key": _get_cached_api_token(business_id)}


def _calculate_duration(start_time_iso: str, end_time_iso: str) -> int:
    """Calculate recall duration in minutes, rounded up to the nearest allowed
    value in REGULAR_DURATIONS. Caps at the maximum allowed value.

    Args:
        start_time_iso: ISO 8601 UTC start time string.
        end_time_iso: ISO 8601 UTC end time string.

    Returns:
        Duration in minutes (one of REGULAR_DURATIONS).
    """
    start = parse_iso_datetime(start_time_iso)
    end = parse_iso_datetime(end_time_iso)
    delta_minutes = math.ceil((end - start).total_seconds() / 60)
    for d in REGULAR_DURATIONS:
        if d >= delta_minutes:
            return d
    logger.warning(
        f"Requested duration {delta_minutes}min exceeds max allowed "
        f"{REGULAR_DURATIONS[-1]}min, capping."
    )
    return REGULAR_DURATIONS[-1]


def request_video(
    vehicle_number: str,
    start_time: str,
    end_time: str,
    business_id: uuid.UUID,
    dry_run: bool = False,
) -> Tuple[Optional[str], Optional[str], int, str]:
    """
    Submit a video recall request to the Motive API.

    Args:
        vehicle_number: Motive vehicle number identifier.
        start_time: ISO 8601 UTC datetime string.
        end_time: ISO 8601 UTC datetime string.
        business_id: UUID of the business (used to resolve the API key).
        dry_run: If True, skip actual API call and return mock response.

    Returns:
        Tuple of (recall_id, None, status_code, status_message).
        - recall_id: string recall ID on success, None on failure.
        - None: placeholder for lowres_id (not applicable in Motive).
        - status_code: HTTP status code (201 on success).
        - status_message: None on success, error string on failure.
    """
    if dry_run:
        return ("dry-run-mock-recall-id", None, HTTP_CODE_CREATED, "dry-run")

    duration = _calculate_duration(start_time, end_time)
    payload = {
        "start_time": start_time,
        "duration": duration,
        "vehicle_number": vehicle_number,
        "recall_type": "regular",
    }
    logger.debug(
        f"Motive video request: vehicle={vehicle_number}, "
        f"start={start_time}, duration={duration}min"
    )

    headers = {**_make_headers(business_id), "Content-Type": "application/json"}

    try:
        response = requests.post(
            VIDEO_RECALL_URL, json=payload, headers=headers, timeout=HTTP_TIMEOUT
        )
        status_code = response.status_code

        if status_code == HTTP_CODE_CREATED:
            recall_id = str(response.json().get("id"))
            logger.info(
                f"Motive video request successful, recall_id={recall_id}"
            )
            return (recall_id, None, status_code, None)

        if status_code == HTTP_CODE_TOO_MANY_REQUESTS:
            retry_after = response.headers.get("Retry-After", "unknown")
            error_msg = response.json().get(
                "error", f"Rate limit exceeded, retry after {retry_after}s"
            )
            logger.warning(f"Motive rate limit hit: {error_msg}")
            return (None, None, status_code, error_msg)

        error_msg = response.json().get("error", response.text)
        logger.warning(f"Motive video request failed ({status_code}): {error_msg}")
        return (None, None, status_code, error_msg)

    except requests.exceptions.RequestException as e:
        logger.error(f"Motive video request exception: {e}")
        return (None, None, 0, str(e))


def get_recall_status(
    recall_id: str, business_id: uuid.UUID
) -> Optional[List[Dict]]:
    """
    Poll the Motive API for the status of a video recall request.

    Args:
        recall_id: The recall ID from a previous request_video call.
        business_id: UUID of the business (used to resolve the API key).

    Returns:
        List of camera dicts from the response, or None if not ready / failed.
    """
    headers = _make_headers(business_id)
    url = f"{VIDEO_RECALL_URL}/{recall_id}"

    try:
        response = requests.get(url, headers=headers, timeout=HTTP_TIMEOUT)

        if response.status_code != HTTP_CODE_SUCCESS:
            logger.error(
                f"Motive recall status failed ({response.status_code}): {response.text}"
            )
            return None

        data = response.json()
        cameras = data.get("cameras", [])
        if not cameras:
            logger.info(
                f"Motive recall {recall_id}: no cameras ready yet "
                f"(status={data.get('status')})"
            )
            return None
        return cameras

    except requests.exceptions.RequestException as e:
        logger.error(f"Motive recall status request error: {e}")
        return None


def find_ready_video(cameras: List[Dict]) -> Optional[Tuple[str, Optional[str]]]:
    """
    Extract the front-facing camera download URL from a cameras list.

    Args:
        cameras: List of camera dicts from a recall status response.

    Returns:
        Tuple of (download_url, expires_at) for the front_facing camera,
        or None if not found / not ready.
    """
    for camera in cameras:
        if (
            camera.get("position") == "front_facing"
            and camera.get("status") == "success"
        ):
            url = camera.get("download_url")
            if url:
                return (url, camera.get("expires_at"))
    logger.info("No successful front_facing camera found in Motive recall response")
    return None


def parse_iso_datetime(dt_str: str) -> datetime:
    """Parse ISO format datetime string to datetime object."""
    if not isinstance(dt_str, str):
        raise ValueError(f"Expected string, got {type(dt_str)}")

    if dt_str.endswith("Z"):
        dt_str = dt_str[:-1] + "+00:00"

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

    raise ValueError(f"Unable to parse datetime string: {dt_str}")


def format_iso_datetime(dt: datetime) -> str:
    """Format datetime to ISO format UTC string for API requests."""
    if dt.tzinfo is None:
        utc_dt = dt.replace(tzinfo=timezone.utc)
    else:
        utc_dt = dt.astimezone(timezone.utc)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def download_video(url: str) -> Optional[str]:
    """Download video from *url* to a system temporary directory.

    Returns:
        The path to the downloaded temp file on success, or None on failure.
        The caller is responsible for cleaning up the temp file and its parent
        directory when done.
    """
    try:
        tmp_dir = tempfile.mkdtemp()
        tmp_file = os.path.join(tmp_dir, "video.mp4")

        with requests.get(url, stream=True, timeout=HTTP_TIMEOUT) as response:
            if response.status_code != HTTP_CODE_SUCCESS:
                logger.error(
                    f"Motive download failed ({response.status_code}) for {url}"
                )
                return None
            with open(tmp_file, "wb") as f:
                for chunk in response.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
        return tmp_file

    except Exception as exc:
        logger.error(f"Motive download error for {url}: {exc}")
        return None
