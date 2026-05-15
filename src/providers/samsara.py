import os
import requests
import tempfile
import time
import uuid
from datetime import timedelta
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Tuple

import logging
from google.cloud import secretmanager

import src.metrics as metrics
from src.db import get_business_name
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
    f"projects/1047555208845/secrets/{DEPLOYMENT_TYPE}-samsara-api-key-"
)

# Endpoints
RETRIEVAL_API_URL = "https://api.samsara.com/cameras/media/retrieval"
MEDIA_API_URL = "https://api.samsara.com/cameras/media"
FLEET_VEHICLES_URL = "https://api.samsara.com/fleet/vehicles"

REQUEST_TOLERANCE = timedelta(seconds=2)
MATCH_TOLERANCE = timedelta(seconds=1)

_API_TOKEN_CACHE: Dict[str, str] = {}

logger = logging.getLogger(__name__)


def get_api_token(business_name: str) -> str:
    """Fetch the Samsara API token from Google Cloud Secret Manager."""
    secret_name = f"{SECRET_NAME_PREFIX}{business_name}"
    try:
        client = secretmanager.SecretManagerServiceClient()
        response = client.access_secret_version(name=f"{secret_name}/versions/latest")
        return response.payload.data.decode("UTF-8")
    except Exception as e:
        logger.error(f"Failed to fetch Samsara API token from Secret Manager: {e}")
        raise


def _get_cached_api_token(business_id: uuid.UUID) -> str:
    bid_str = str(business_id)
    if bid_str not in _API_TOKEN_CACHE:
        _API_TOKEN_CACHE[bid_str] = get_api_token(_resolve_business_name(business_id))
    return _API_TOKEN_CACHE[bid_str]


def get_fleet_vehicles(business_id: uuid.UUID) -> List[dict]:
    """Fetch all vehicles from the Samsara fleet API. Handles cursor-based pagination."""
    headers = {"Authorization": f"Bearer {_get_cached_api_token(business_id)}"}
    all_vehicles = []
    params = {}
    time_start = time.time()

    while True:
        response = requests.get(
            FLEET_VEHICLES_URL, headers=headers, params=params, timeout=HTTP_TIMEOUT
        )
        if response.status_code != HTTP_CODE_SUCCESS:
            logger.error(
                f"Samsara fleet vehicles API failed ({response.status_code}): {response.text}"
            )
            metrics.provider_request("samsara", "get_fleet_vehicles", "failed", time.time() - time_start)
            return all_vehicles

        body = response.json()
        all_vehicles.extend(body.get("data", []))

        pagination = body.get("pagination", {})
        if pagination.get("hasNextPage") and pagination.get("endCursor"):
            params["after"] = pagination["endCursor"]
        else:
            break

    metrics.provider_request("samsara", "get_fleet_vehicles", "success", time.time() - time_start)
    logger.info(f"Retrieved {len(all_vehicles)} vehicles from Samsara fleet API")
    return all_vehicles


def request_video(
    vehicle_id: str,
    start_time: str,
    end_time: str,
    business_id: uuid.UUID,
    dry_run: bool = False,
) -> Tuple[Optional[str], Optional[str], int, str]:
    """Request high-res and low-res video retrieval from Samsara.

    Returns:
        (highres_retrieval_id, lowres_retrieval_id, status_code, status_message)
    """
    if dry_run:
        return ("dry-run-mock-retrieval-id", "dry-run-mock-lowres-retrieval-id", HTTP_CODE_SUCCESS, "dry-run")

    base_payload = {
        "vehicleId": vehicle_id,
        "inputs": ["dashcamRoadFacing", "analog1", "analog2", "analog3", "analog4"],
        "startTime": start_time,
        "endTime": end_time,
    }
    logger.debug(f"Samsara video request: {vehicle_id}, {start_time}, {end_time}")

    headers = {
        "Authorization": f"Bearer {_get_cached_api_token(business_id)}",
        "Content-Type": "application/json",
    }

    highres_id, highres_code, highres_msg = _send_retrieval_request(
        {**base_payload, "mediaType": "videoHighRes"}, headers, "high-res"
    )
    time.sleep(1)
    lowres_id, lowres_code, lowres_msg = _send_retrieval_request(
        {**base_payload, "mediaType": "videoLowRes"}, headers, "low-res"
    )

    return (
        highres_id,
        lowres_id,
        highres_code if not highres_id else lowres_code,
        highres_msg if not highres_id else lowres_msg,
    )


def _send_retrieval_request(
    payload: dict, headers: dict, label: str
) -> Tuple[Optional[str], int, str]:
    try:
        time_start = time.time()
        response = requests.post(
            RETRIEVAL_API_URL, json=payload, headers=headers, timeout=HTTP_TIMEOUT
        )
        duration = time.time() - time_start
        body = response.json()

        if response.status_code == HTTP_CODE_SUCCESS:
            data = body.get("data", {})
            retrieval_id = data.get("retrievalId")
            logger.info(f"{label} video request successful, retrieval_id={retrieval_id}")
            metrics.samsara_request("retrieval", "POST", str(response.status_code), duration)
            return (retrieval_id, HTTP_CODE_SUCCESS, data.get("quotaStatus"))

        error_msg = body.get("message")
        logger.info(f"{label} video request failed ({response.status_code}): {error_msg}")
        metrics.samsara_request("retrieval", "POST", str(response.status_code), duration)
        return (None, response.status_code, error_msg)
    except requests.exceptions.RequestException as e:
        logger.error(f"{label} video request exception: {e}")
        return (None, 0, str(e))


def request_media_metadata(
    vehicle_id: str, start_time: datetime, end_time: datetime, business_id: uuid.UUID
) -> Optional[List[Dict]]:
    """Query the Samsara media endpoint for available clips in a time window."""
    headers = {"Authorization": f"Bearer {_get_cached_api_token(business_id)}"}
    params = {
        "vehicleIds": vehicle_id,
        "startTime": format_iso_datetime(start_time - REQUEST_TOLERANCE),
        "endTime": format_iso_datetime(end_time + REQUEST_TOLERANCE),
    }

    time_start = time.time()
    response = requests.get(MEDIA_API_URL, headers=headers, params=params, timeout=HTTP_TIMEOUT)
    duration = time.time() - time_start

    metrics.samsara_request("media", "GET", str(response.status_code), duration)

    if response.status_code != HTTP_CODE_SUCCESS:
        logger.error(f"Samsara media API failed ({response.status_code}): {response.text}")
        return None

    media = response.json().get("data", {}).get("media", [])
    if not media:
        logger.info("No media found in Samsara media metadata response")
        return None
    return media


def find_matching_video(
    media_items: Iterable[Dict], start_ref: datetime, end_ref: datetime
) -> Optional[Tuple]:
    """Select the first matching videoHighRes segment near the requested window.

    Returns:
        (url, available_at) or None.
    """
    for idx, item in enumerate(media_items):
        if item.get("mediaType") != "videoHighRes":
            continue
        try:
            video_start = parse_iso_datetime(item["startTime"])
            video_end = parse_iso_datetime(item["endTime"])
        except (KeyError, ValueError) as e:
            logger.error(f"Error parsing video times for media #{idx}: {e}")
            continue

        if (
            abs(video_start - start_ref) <= MATCH_TOLERANCE
            and abs(video_end - end_ref) <= MATCH_TOLERANCE
        ):
            url_info = item.get("urlInfo")
            if not url_info:
                logger.error(f"No urlInfo for media #{idx}")
                continue
            return (url_info["url"], item.get("availableAtTime"))

    return None


def get_retrieval_media(
    retrieval_id: str, business_id: uuid.UUID
) -> Optional[List[Dict]]:
    """Poll the Samsara retrieval endpoint for media by retrieval ID."""
    headers = {"Authorization": f"Bearer {_get_cached_api_token(business_id)}"}
    time_start = time.time()
    try:
        response = requests.get(
            RETRIEVAL_API_URL,
            headers=headers,
            params={"retrievalId": retrieval_id},
            timeout=HTTP_TIMEOUT,
        )
        if response.status_code != HTTP_CODE_SUCCESS:
            logger.error(f"Samsara retrieval API failed ({response.status_code}): {response.text}")
            metrics.provider_request("samsara", "get_retrieval_media", "failed", time.time() - time_start)
            return None

        metrics.provider_request("samsara", "get_retrieval_media", "success", time.time() - time_start)
        media = response.json().get("data", {}).get("media", [])
        if not media:
            logger.info(f"No media found for retrieval_id={retrieval_id}")
            return None
        return media
    except requests.exceptions.RequestException as e:
        logger.error(f"Samsara retrieval API request error: {e}")
        metrics.provider_request("samsara", "get_retrieval_media", "failed", time.time() - time_start)
        return None


def download_video(url: str) -> Optional[str]:
    """Download video from URL to a temporary file. Returns local path or None."""
    try:
        tmp_dir = tempfile.mkdtemp()
        tmp_file = os.path.join(tmp_dir, "video.mp4")

        time_start = time.time()
        with requests.get(url, stream=True, timeout=HTTP_TIMEOUT) as response:
            http_status = str(response.status_code)
            if response.status_code != HTTP_CODE_SUCCESS:
                metrics.samsara_request("download", "GET", http_status, time.time() - time_start)
                logger.error(f"Samsara download failed ({response.status_code}) for {url}")
                return None
            with open(tmp_file, "wb") as f:
                for chunk in response.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
        metrics.samsara_request("download", "GET", http_status, time.time() - time_start)
        return tmp_file
    except Exception as exc:
        logger.error(f"Samsara download error for {url}: {exc}")
        return None
