import math
import os
import requests
import tempfile
import time
import uuid
from datetime import datetime
from typing import Dict, List, Optional, Tuple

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
HTTP_CODE_CREATED = 201
HTTP_CODE_CONFLICT = 409
HTTP_CODE_TOO_MANY_REQUESTS = 429

# Secret Manager
DEPLOYMENT_TYPE = os.environ.get("ENVIRONMENT", "development")
SECRET_NAME_PREFIX = (
    f"projects/1047555208845/secrets/{DEPLOYMENT_TYPE}-motive-api-key-"
)

# Endpoints
BASE_URL = "https://api.gomotive.com/v1"
VIDEO_RECALL_URL = f"{BASE_URL}/video_recall_requests"
VEHICLES_URL = f"{BASE_URL}/vehicles"

# Recall duration must be one of these values (minutes)
REGULAR_DURATIONS = [1, 2, 3]

_API_TOKEN_CACHE: Dict[str, str] = {}

logger = logging.getLogger(__name__)


def get_api_token(business_name: str) -> str:
    """Fetch the Motive API token from Google Cloud Secret Manager."""
    secret_name = f"{SECRET_NAME_PREFIX}{business_name}"
    try:
        client = secretmanager.SecretManagerServiceClient()
        response = client.access_secret_version(name=f"{secret_name}/versions/latest")
        return response.payload.data.decode("UTF-8")
    except Exception as e:
        logger.error(f"Failed to fetch Motive API token from Secret Manager: {e}")
        raise


def _get_cached_api_token(business_id: uuid.UUID) -> str:
    bid_str = str(business_id)
    if bid_str not in _API_TOKEN_CACHE:
        _API_TOKEN_CACHE[bid_str] = get_api_token(_resolve_business_name(business_id))
    return _API_TOKEN_CACHE[bid_str]


def _make_headers(business_id: uuid.UUID) -> dict:
    return {"X-Api-Key": _get_cached_api_token(business_id)}


def get_fleet_vehicles(business_id: uuid.UUID) -> List[dict]:
    """Fetch all vehicles from Motive. Handles page-based pagination.

    Returns list of dicts where 'id' is the vehicle_number used by request_video().
    """
    headers = _make_headers(business_id)
    all_vehicles = []
    page = 1
    time_start = time.time()

    while True:
        try:
            response = requests.get(
                VEHICLES_URL,
                headers=headers,
                params={"per_page": 100, "page_no": page},
                timeout=HTTP_TIMEOUT,
            )
            if response.status_code != HTTP_CODE_SUCCESS:
                logger.error(
                    f"Motive vehicles API failed ({response.status_code}): {response.text}"
                )
                metrics.provider_request("motive", "get_fleet_vehicles", "failed", time.time() - time_start)
                return all_vehicles

            body = response.json()
            for v in body.get("vehicles", []):
                all_vehicles.append({
                    "id": str(v.get("number", v.get("id", ""))),
                    "name": f"{v.get('make', '')} {v.get('model', '')}".strip(),
                    "_raw": v,
                })

            pagination = body.get("pagination", {})
            if page * pagination.get("per_page", 100) >= pagination.get("total", 0):
                break
            page += 1

        except requests.exceptions.RequestException as e:
            logger.error(f"Motive vehicles request error: {e}")
            metrics.provider_request("motive", "get_fleet_vehicles", "failed", time.time() - time_start)
            return all_vehicles

    metrics.provider_request("motive", "get_fleet_vehicles", "success", time.time() - time_start)
    logger.info(f"Retrieved {len(all_vehicles)} vehicles from Motive fleet API")
    return all_vehicles


def _calculate_duration(start_time_iso: str, end_time_iso: str) -> int:
    """Round clip duration up to the nearest allowed recall duration (minutes)."""
    start = parse_iso_datetime(start_time_iso)
    end = parse_iso_datetime(end_time_iso)
    delta_minutes = math.ceil((end - start).total_seconds() / 60)
    for d in REGULAR_DURATIONS:
        if d >= delta_minutes:
            return d
    logger.warning(
        f"Requested duration {delta_minutes}min exceeds max {REGULAR_DURATIONS[-1]}min, capping."
    )
    return REGULAR_DURATIONS[-1]


def request_video(
    vehicle_id: str,
    start_time: str,
    end_time: str,
    business_id: uuid.UUID,
    dry_run: bool = False,
) -> Tuple[Optional[str], Optional[str], int, str]:
    """Submit a video recall request to Motive.

    Returns:
        (recall_id, None, status_code, status_message)
        409 Conflict is returned as (None, None, 409, "conflict") — treat as reused.
    """
    if dry_run:
        return ("dry-run-mock-recall-id", None, HTTP_CODE_CREATED, "dry-run")

    duration = _calculate_duration(start_time, end_time)
    payload = {
        "start_time": start_time,
        "duration": duration,
        "vehicle_number": vehicle_id,
        "recall_type": "regular",
    }
    logger.debug(f"Motive video request: vehicle={vehicle_id}, start={start_time}, duration={duration}min")

    headers = {**_make_headers(business_id), "Content-Type": "application/json"}

    time_start = time.time()
    try:
        response = requests.post(VIDEO_RECALL_URL, json=payload, headers=headers, timeout=HTTP_TIMEOUT)
        status_code = response.status_code

        if status_code == HTTP_CODE_CREATED:
            recall_id = str(response.json().get("id"))
            logger.info(f"Motive video request successful, recall_id={recall_id}")
            metrics.provider_request("motive", "request_video", "success", time.time() - time_start)
            return (recall_id, None, status_code, None)

        if status_code == HTTP_CODE_CONFLICT:
            logger.info(
                f"Motive video recall already exists for vehicle={vehicle_id}, start={start_time} (409)"
            )
            metrics.provider_request("motive", "request_video", "success", time.time() - time_start)
            return (None, None, status_code, "conflict")

        if status_code == HTTP_CODE_TOO_MANY_REQUESTS:
            retry_after = response.headers.get("Retry-After", "unknown")
            error_msg = response.json().get("error", f"Rate limit exceeded, retry after {retry_after}s")
            logger.warning(f"Motive rate limit: {error_msg}")
            metrics.provider_request("motive", "request_video", "failed", time.time() - time_start)
            return (None, None, status_code, error_msg)

        error_msg = response.json().get("error", response.text)
        logger.warning(f"Motive video request failed ({status_code}): {error_msg}")
        metrics.provider_request("motive", "request_video", "failed", time.time() - time_start)
        return (None, None, status_code, error_msg)

    except requests.exceptions.RequestException as e:
        logger.error(f"Motive video request exception: {e}")
        metrics.provider_request("motive", "request_video", "failed", time.time() - time_start)
        return (None, None, 0, str(e))


def get_retrieval_media(
    recall_id: str, business_id: uuid.UUID
) -> Optional[List[Dict]]:
    """Poll Motive for the status of a recall request.

    Returns list of camera dicts when ready, None if not ready or failed.
    """
    url = f"{VIDEO_RECALL_URL}/{recall_id}"
    time_start = time.time()
    try:
        response = requests.get(url, headers=_make_headers(business_id), timeout=HTTP_TIMEOUT)

        if response.status_code == HTTP_CODE_TOO_MANY_REQUESTS:
            retry_after = response.headers.get("Retry-After", "unknown")
            logger.warning(f"Motive rate limit polling recall {recall_id}, retry after {retry_after}s")
            metrics.provider_request("motive", "get_retrieval_media", "failed", time.time() - time_start)
            return None

        if response.status_code != HTTP_CODE_SUCCESS:
            logger.error(f"Motive recall status failed ({response.status_code}): {response.text}")
            metrics.provider_request("motive", "get_retrieval_media", "failed", time.time() - time_start)
            return None

        metrics.provider_request("motive", "get_retrieval_media", "success", time.time() - time_start)
        data = response.json()
        cameras = data.get("cameras", [])
        if not cameras:
            logger.info(f"Motive recall {recall_id}: no cameras ready (status={data.get('status')})")
            return None
        return cameras

    except requests.exceptions.RequestException as e:
        logger.error(f"Motive recall status request error: {e}")
        metrics.provider_request("motive", "get_retrieval_media", "failed", time.time() - time_start)
        return None


def find_matching_video(
    cameras: List[Dict],
    start_ref: Optional[datetime] = None,
    end_ref: Optional[datetime] = None,
) -> Optional[Tuple[str, Optional[str]]]:
    """Extract the front-facing camera download URL from a cameras list.

    start_ref / end_ref are accepted for interface compatibility but unused —
    Motive signals readiness via camera status, not timestamps.

    Returns:
        (download_url, expires_at) or None.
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


def download_video(url: str) -> Optional[str]:
    """Download video from URL to a temporary file. Returns local path or None."""
    time_start = time.time()
    try:
        tmp_dir = tempfile.mkdtemp()
        tmp_file = os.path.join(tmp_dir, "video.mp4")

        with requests.get(url, stream=True, timeout=HTTP_TIMEOUT) as response:
            if response.status_code != HTTP_CODE_SUCCESS:
                logger.error(f"Motive download failed ({response.status_code}) for {url}")
                metrics.provider_request("motive", "download_video", "failed", time.time() - time_start)
                return None
            with open(tmp_file, "wb") as f:
                for chunk in response.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
        metrics.provider_request("motive", "download_video", "success", time.time() - time_start)
        return tmp_file

    except Exception as exc:
        logger.error(f"Motive download error for {url}: {exc}")
        metrics.provider_request("motive", "download_video", "failed", time.time() - time_start)
        return None
