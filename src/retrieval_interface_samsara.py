import csv
import os
import requests
import sys
import tempfile
import uuid
from datetime import datetime, timezone, timedelta
from typing import Optional, Tuple, Dict, List, Iterable
import time
import logging
from pathlib import Path
from google.cloud import secretmanager

from src.db import get_business_name
import src.metrics as metrics


# API Configuration
HTTP_TIMEOUT = 30
HTTP_CODE_SUCCESS = 200

# Secret Manager Configuration
DEPLOYMENT_TYPE = os.environ.get("ENVIRONMENT", "development")
SECRET_NAME_PREFIX = (
    f"projects/1047555208845/secrets/{DEPLOYMENT_TYPE}-samsara-api-key-"
)

# Retrieval
RETRIEVAL_API_URL = "https://api.samsara.com/cameras/media/retrieval"

# Media downloading
MEDIA_API_URL = "https://api.samsara.com/cameras/media"
REQUEST_TOLERANCE = timedelta(seconds=2)
MATCH_TOLERANCE = timedelta(seconds=1)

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
    Fetch the Samsara API token from Google Cloud Secret Manager.

    Args:
        business_name: The business name used to construct the secret path.

    Returns:
        The API token as a string

    Raises:
        Exception: If the secret cannot be retrieved
    """
    secret_name = f"{SECRET_NAME_PREFIX}{business_name}"
    try:
        client = secretmanager.SecretManagerServiceClient()
        response = client.access_secret_version(name=f"{secret_name}/versions/latest")
        return response.payload.data.decode("UTF-8")
    except Exception as e:
        logger.error(f"Failed to fetch API token from Secret Manager: {e}")
        raise


def _get_cached_api_token(business_id: uuid.UUID) -> str:
    """Get the API token for *business_id*, fetching from Secret Manager if not
    already cached."""
    bid_str = str(business_id)
    if bid_str not in _API_TOKEN_CACHE:
        business_name = _resolve_business_name(business_id)
        _API_TOKEN_CACHE[bid_str] = get_api_token(business_name)
    return _API_TOKEN_CACHE[bid_str]


FLEET_VEHICLES_URL = "https://api.samsara.com/fleet/vehicles"


def get_fleet_vehicles(business_id: uuid.UUID) -> List[dict]:
    """Fetch all vehicles from the Samsara fleet API for a business.

    Handles cursor-based pagination automatically.

    Returns:
        List of vehicle dicts, each containing at least 'id' and 'name'.
    """
    token = _get_cached_api_token(business_id)
    headers = {"Authorization": f"Bearer {token}"}
    all_vehicles = []
    params = {}

    while True:
        response = requests.get(
            FLEET_VEHICLES_URL, headers=headers, params=params, timeout=HTTP_TIMEOUT
        )
        if response.status_code != HTTP_CODE_SUCCESS:
            logger.error(
                f"Samsara fleet vehicles API failed ({response.status_code}): {response.text}"
            )
            return all_vehicles

        body = response.json()
        all_vehicles.extend(body.get("data", []))

        pagination = body.get("pagination", {})
        if pagination.get("hasNextPage") and pagination.get("endCursor"):
            params["after"] = pagination["endCursor"]
        else:
            break

    logger.info(f"Retrieved {len(all_vehicles)} vehicles from Samsara fleet API")
    return all_vehicles


def request_video(
    vehicle_id: str,
    start_time: str,
    end_time: str,
    business_id: uuid.UUID,
    dry_run: bool = False,
) -> Tuple[Optional[str], Optional[str], int, str]:
    """
    Make POST requests to Samsara API for video retrieval (high-res and low-res).

    Both requests are independent — one may fail without affecting the other.
    A 1-second pause separates the two requests.

    Args:
        vehicle_id: Samsara vehicle identifier
        start_time: ISO format UTC datetime string
        end_time: ISO format UTC datetime string
        business_id: UUID of the business (used to resolve the API key)
        dry_run: If True, skip actual API call and return mock response

    Returns:
        Tuple of (retrievalId, lowres_retrieval_id, status_code, status_message)
        - retrievalId: retrievalId from high-res response if status 200, None otherwise
        - lowres_retrieval_id: retrievalId from low-res response if successful, None otherwise
        - status_code: HTTP status code from high-res response
        - status_message: quota status on success, error message on failure
    """
    base_payload = {
        "vehicleId": vehicle_id,
        "inputs": ["dashcamRoadFacing", "analog1", "analog2", "analog3", "analog4"],
        "startTime": start_time,
        "endTime": end_time,
    }
    logger.debug(f"Video request: {vehicle_id}, {start_time},  {end_time}")

    if dry_run:
        return ("dry-run-mock-retrieval-id", "dry-run-mock-lowres-retrieval-id", HTTP_CODE_SUCCESS, "dry-run")

    headers = {
        "Authorization": f"Bearer {_get_cached_api_token(business_id)}",
        "Content-Type": "application/json",
    }

    # High-res request
    highres_retrieval_id, highres_status_code, highres_status_message = _send_retrieval_request(
        {**base_payload, "mediaType": "videoHighRes"}, headers, "high-res"
    )

    # Low-res request (independent, after 1s delay)
    time.sleep(1) # Samsara API only has a 100 req/min limit for this endpoint
    lowres_retrieval_id, lowres_status_code, lowres_status_message = _send_retrieval_request(
        {**base_payload, "mediaType": "videoLowRes"}, headers, "low-res"
    )

    # we're only using the status code and message in case of error, so return the worst-case values
    return (highres_retrieval_id, lowres_retrieval_id, \
        highres_status_code if not highres_retrieval_id else lowres_status_code, \
        highres_status_message if not highres_retrieval_id else lowres_status_message)


def _send_retrieval_request(
    payload: dict, headers: dict, label: str
) -> Tuple[Optional[str], int, str]:
    """Send a single retrieval request to the Samsara API.

    Args:
        payload: The JSON payload for the request.
        headers: HTTP headers including authorization.
        label: Human-readable label for logging (e.g. "high-res", "low-res").

    Returns:
        Tuple of (retrieval_id, status_code, message).
    """
    try:
        request_start = time.time()
        response = requests.post(
            RETRIEVAL_API_URL, json=payload, headers=headers, timeout=HTTP_TIMEOUT
        )
        metrics.samsara_request("retrieval", "POST", str(response.status_code), time.time() - request_start)
        status_code = response.status_code

        if status_code == HTTP_CODE_SUCCESS:
            response_data = response.json().get("data")
            logger.debug(f"{label} response_data: {response_data}")
            retrieval_id = response_data.get("retrievalId")
            logger.info(f"{label} video request successful, retrieval_id={retrieval_id}")
            return (retrieval_id, status_code, response_data.get("quotaStatus"))
        else:
            error_msg = response.json().get("message")
            logger.info(f"{label} video request failed ({status_code}): {error_msg}")
            return (None, status_code, error_msg)
    except requests.exceptions.RequestException as e:
        logger.error(f"{label} video request exception: {e}")
        return (None, 0, str(e))


def parse_datetime(dt_str: str) -> datetime:
    """Parse datetime string from CSV format to datetime object."""
    # Format: "2025-11-14 12:18:14.000"
    return datetime.strptime(dt_str, "%Y-%m-%d %H:%M:%S.%f")


def datetime_to_iso_utc(dt: datetime) -> str:
    """Convert datetime to ISO format UTC string, rounded to nearest second."""
    # Convert to UTC first if timezone-aware, otherwise treat as UTC
    if dt.tzinfo is None:
        utc_dt = dt
    else:
        utc_dt = dt.astimezone(timezone.utc)

    # Round to nearest second by adding 0.5 seconds and truncating microseconds
    rounded_dt = utc_dt + timedelta(seconds=0.5)
    rounded_dt = rounded_dt.replace(microsecond=0)

    # Format: YYYY-MM-DDTHH:MM:SSZ (no fractional seconds)
    return rounded_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def format_iso_datetime(dt: datetime) -> str:
    """Format datetime to ISO format UTC string for API requests."""
    # Convert to UTC if timezone-aware, otherwise treat as UTC
    if dt.tzinfo is None:
        utc_dt = dt.replace(tzinfo=timezone.utc)
    else:
        utc_dt = dt.astimezone(timezone.utc)

    # Format: YYYY-MM-DDTHH:MM:SSZ
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_datetime(dt_str: str) -> datetime:
    """Parse ISO format datetime string to datetime object."""
    if not isinstance(dt_str, str):
        raise ValueError(f"Expected string, got {type(dt_str)}")

    # Handle 'Z' suffix (UTC indicator)
    if dt_str.endswith("Z"):
        dt_str = dt_str[:-1] + "+00:00"

    # Try parsing with timezone info first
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

    # Try parsing without timezone info (assume UTC)
    for fmt in [
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S.%f",
        "%Y-%m-%d %H:%M:%S",
    ]:
        try:
            dt = datetime.strptime(dt_str, fmt)
            # Assume UTC if no timezone info
            return dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue

    # If all fail, raise error
    raise ValueError(f"Unable to parse datetime string: {dt_str}")


def request_media_metadata(
    vehicle_id: str, start_time: datetime, end_time: datetime, business_id: uuid.UUID
) -> Optional[Dict]:
    """Query the Samsara media endpoint and return JSON payload on success."""
    headers = {"Authorization": f"Bearer {_get_cached_api_token(business_id)}"}
    params = {
        "vehicleIds": vehicle_id,
        "startTime": format_iso_datetime(start_time - REQUEST_TOLERANCE),
        "endTime": format_iso_datetime(end_time + REQUEST_TOLERANCE),
    }

    request_start = time.time()
    response = requests.get(
        MEDIA_API_URL, headers=headers, params=params, timeout=HTTP_TIMEOUT
    )
    metrics.samsara_request("media", "GET", str(response.status_code), time.time() - request_start)
    if response.status_code != HTTP_CODE_SUCCESS:
        logger.error(f"Request failed ({response.status_code}): {response.text}")
        return None

    data_json = response.json().get("data", {})
    if not data_json:
        logger.warning(f"No data found in media metadata response")
        return None
    media_json = data_json.get("media", [])
    if not media_json:
        logger.info(f"No media found in media metadata response")
        return None
    return media_json


def within_tolerance(candidate: datetime, reference: datetime) -> bool:
    """Return True if candidate is within MATCH_TOLERANCE of reference."""
    return abs(candidate - reference) <= MATCH_TOLERANCE


def find_matching_video(
    media_items: Iterable[Dict], start_ref: datetime, end_ref: datetime
) -> List[Dict]:
    """Select matching videoHighRes segments near the requested times."""
    matches = []
    for idx, cur_media_item in enumerate(media_items):
        if cur_media_item.get("mediaType") != "videoHighRes":
            continue
        try:
            video_start = parse_iso_datetime(cur_media_item["startTime"])
            video_end = parse_iso_datetime(cur_media_item["endTime"])
        except (KeyError, ValueError) as e:
            logger.error(
                f"Error parsing video start or end time for media #{idx}: "
                f"{repr(cur_media_item.get('startTime'))} - {repr(cur_media_item.get('endTime'))}: {e}"
            )
            continue

        if within_tolerance(video_start, start_ref) and within_tolerance(
            video_end, end_ref
        ):
            url_info = cur_media_item.get("urlInfo", None)
            if not url_info:
                logger.error(f"No urlInfo found for media #{idx}")
                continue
            return (url_info["url"], cur_media_item.get("availableAtTime", None))
    return None


def get_retrieval_media(
    retrieval_id: str, business_id: uuid.UUID
) -> Optional[List[Dict]]:
    """Query the Samsara retrieval endpoint for media by retrieval ID.

    Args:
        retrieval_id: The retrieval ID from a previous video request.
        business_id: UUID of the business (used to resolve the API key).

    Returns:
        List of media dicts from the response, or None on failure.
    """
    headers = {"Authorization": f"Bearer {_get_cached_api_token(business_id)}"}
    params = {"retrievalId": retrieval_id}

    try:
        response = requests.get(
            RETRIEVAL_API_URL, headers=headers, params=params, timeout=HTTP_TIMEOUT
        )
        if response.status_code != HTTP_CODE_SUCCESS:
            logger.error(
                f"Retrieval API failed ({response.status_code}): {response.text}"
            )
            return None

        data = response.json().get("data", {})
        media = data.get("media", [])
        if not media:
            logger.info(f"No media found for retrieval_id={retrieval_id}")
            return None
        return media
    except requests.exceptions.RequestException as e:
        logger.error(f"Retrieval API request error: {e}")
        return None


def download_video(url: str) -> Optional[str]:
    """Download video from *url* to a system temporary directory.

    Returns:
        The path to the downloaded temp file on success, or ``None`` on any
        failure.  The caller is responsible for cleaning up the temp file and
        its parent directory when done.
    """
    try:
        tmp_dir = tempfile.mkdtemp()
        tmp_file = os.path.join(tmp_dir, "video.mp4")

        download_start = time.time()
        with requests.get(url, stream=True, timeout=HTTP_TIMEOUT) as response:
            http_status = str(response.status_code)
            if response.status_code != HTTP_CODE_SUCCESS:
                metrics.samsara_request("download", "GET", http_status, time.time() - download_start)
                logger.error(
                    f"Download failed ({response.status_code}) for {url}",
                )
                return None
            with open(tmp_file, "wb") as f:
                for chunk in response.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
        metrics.samsara_request("download", "GET", http_status, time.time() - download_start)

        return tmp_file

    except Exception as exc:
        logger.error(f"Download error for {url}: {exc}")
        return None
