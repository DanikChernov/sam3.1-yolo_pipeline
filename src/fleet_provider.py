"""
Unified fleet-camera provider interface.

Usage:
    from src.fleet_provider import get_provider

    provider = get_provider(business_id)
    vehicles  = provider.get_fleet_vehicles(business_id)
    traj_df   = provider.get_trajectory(vehicle_id, business_id, start, end)
    rid, _, code, msg = provider.request_video(vehicle_id, start, end, business_id)
    media     = provider.get_retrieval_media(rid, business_id)
    desc, at  = provider.find_matching_video(media, start, end, business_id)
    path      = provider.download_video(desc)

Provider is resolved from hh_core.hh_business.fleet_provider by business_id.
Accepted values: "samsara", "motive", "geotab".
"""

import logging
import os
import uuid
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests
from pyproj import Transformer

from google.cloud import secretmanager
from google.api_core.exceptions import NotFound

from src.providers import geotab, motive, samsara
from src.db import get_business_name

logger = logging.getLogger(__name__)

_HTTP_TIMEOUT = 30
_SAMSARA_STATS_URL = "https://api.samsara.com/fleet/vehicles/stats/history"
_MOTIVE_LOCATIONS_URL = "https://api.gomotive.com/v1/vehicle_locations"
_EMPTY_DF = pd.DataFrame(columns=["timestamp", "lat", "lon", "x", "y"])


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _parse_iso(ts_str: str) -> float:
    return datetime.fromisoformat(ts_str.replace("Z", "+00:00")).timestamp()


def _build_trajectory_df(rows: List[Dict]) -> pd.DataFrame:
    """Convert list of {timestamp, lat, lon} dicts to a trajectory DataFrame with UTM columns."""
    if not rows:
        return _EMPTY_DF.copy()

    df = pd.DataFrame(rows).sort_values("timestamp").reset_index(drop=True)

    mean_lon = df["lon"].mean()
    mean_lat = df["lat"].mean()
    utm_zone = int(np.floor((mean_lon + 180) / 6) + 1)
    epsg_code = (32600 if mean_lat >= 0 else 32700) + utm_zone

    transformer = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg_code}", always_xy=True)
    x_coords, y_coords = transformer.transform(df["lon"].values, df["lat"].values)
    df["x"] = x_coords
    df["y"] = y_coords
    return df


# ---------------------------------------------------------------------------
# Provider-specific trajectory implementations
# ---------------------------------------------------------------------------

def _get_trajectory_samsara(
    vehicle_id: str,
    business_id: uuid.UUID,
    start_time: datetime,
    end_time: datetime,
) -> pd.DataFrame:
    headers = {"Authorization": f"Bearer {samsara._get_cached_api_token(business_id)}"}
    params = {
        "vehicleIds": vehicle_id,
        "types": "gps",
        "startTime": start_time.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "endTime": end_time.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    try:
        resp = requests.get(_SAMSARA_STATS_URL, headers=headers, params=params, timeout=_HTTP_TIMEOUT)
        if resp.status_code != 200:
            logger.error(f"Samsara stats API failed ({resp.status_code}): {resp.text}")
            return _EMPTY_DF.copy()
    except requests.exceptions.RequestException as exc:
        logger.error(f"Samsara stats API request error: {exc}")
        return _EMPTY_DF.copy()

    data = resp.json().get("data", [])
    gps_points = data[0].get("gps", []) if data else []

    rows = []
    for pt in gps_points:
        lat, lon = pt.get("latitude"), pt.get("longitude")
        if lat is None or lon is None:
            continue
        try:
            rows.append({"timestamp": _parse_iso(pt.get("time", "")), "lat": lat, "lon": lon})
        except (ValueError, AttributeError):
            continue

    return _build_trajectory_df(rows)


def _get_trajectory_motive(
    vehicle_id: str,
    business_id: uuid.UUID,
    start_time: datetime,
    end_time: datetime,
) -> pd.DataFrame:
    url = f"{_MOTIVE_LOCATIONS_URL}/{vehicle_id}"
    headers = motive._make_headers(business_id)
    params = {
        "start_time": start_time.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "end_time": end_time.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    try:
        resp = requests.get(url, headers=headers, params=params, timeout=_HTTP_TIMEOUT)
        if resp.status_code != 200:
            logger.error(f"Motive vehicle locations API failed ({resp.status_code}): {resp.text}")
            return _EMPTY_DF.copy()
    except requests.exceptions.RequestException as exc:
        logger.error(f"Motive vehicle locations API request error: {exc}")
        return _EMPTY_DF.copy()

    locations = resp.json().get("data", {}).get("vehicle_locations", [])

    rows = []
    for loc in locations:
        lat, lon = loc.get("lat"), loc.get("lon")
        if lat is None or lon is None:
            continue
        try:
            rows.append({"timestamp": _parse_iso(loc.get("located_at", "")), "lat": lat, "lon": lon})
        except (ValueError, AttributeError):
            continue

    return _build_trajectory_df(rows)


def _get_trajectory_geotab(
    vehicle_id: str,
    business_id: uuid.UUID,
    start_time: datetime,
    end_time: datetime,
) -> pd.DataFrame:
    try:
        credentials, server = geotab._get_cached_session(business_id)
        result = geotab._geotab_rpc(
            server,
            "Get",
            {
                "typeName": "LogRecord",
                "search": {
                    "deviceSearch": {"id": vehicle_id},
                    "fromDate": geotab.format_iso_datetime(start_time),
                    "toDate": geotab.format_iso_datetime(end_time),
                },
            },
            credentials,
        )
    except Exception as exc:
        logger.error(f"GeoTab LogRecord query failed: {exc}")
        return _EMPTY_DF.copy()

    rows = []
    for rec in (result or []):
        lat, lon = rec.get("latitude"), rec.get("longitude")
        if lat is None or lon is None:
            continue
        try:
            rows.append({"timestamp": _parse_iso(rec.get("dateTime", "")), "lat": lat, "lon": lon})
        except (ValueError, AttributeError):
            continue

    return _build_trajectory_df(rows)


# ---------------------------------------------------------------------------
# Abstract base class
# ---------------------------------------------------------------------------

class FleetProvider(ABC):
    """Unified interface for fleet camera providers."""

    @abstractmethod
    def get_fleet_vehicles(self, business_id: uuid.UUID) -> List[dict]:
        """Return vehicles. Each dict has at least 'id' and 'name'."""

    @abstractmethod
    def request_video(
        self,
        vehicle_id: str,
        start_time: str,
        end_time: str,
        business_id: uuid.UUID,
        dry_run: bool = False,
    ) -> Tuple[Optional[str], Optional[str], int, str]:
        """Request video retrieval. Returns (retrieval_id, lowres_id, status_code, message)."""

    @abstractmethod
    def get_retrieval_media(
        self,
        retrieval_id: str,
        business_id: uuid.UUID,
    ) -> Optional[List[Dict]]:
        """Poll retrieval status. Returns media list or None if not ready."""

    @abstractmethod
    def find_matching_video(
        self,
        media_items: Any,
        start_ref: datetime,
        end_ref: datetime,
        business_id: Optional[uuid.UUID] = None,
    ) -> Optional[Tuple]:
        """Select best matching video. Returns (descriptor, available_at) or None."""

    @abstractmethod
    def download_video(self, descriptor: Any) -> Optional[str]:
        """Download video. descriptor comes from find_matching_video. Returns local file path."""

    @abstractmethod
    def download_descriptor_from_media_item(
        self, media_item: Dict, business_id: uuid.UUID
    ) -> Any:
        """Extract the download descriptor from a raw media item returned by get_retrieval_media.

        The returned value is suitable for passing directly to download_video():
          - Samsara / Motive: URL string
          - GeoTab: dict {"id": ..., "business_id": ...}
        Returns None if the descriptor cannot be extracted.
        """

    @abstractmethod
    def get_trajectory(
        self,
        vehicle_id: str,
        business_id: uuid.UUID,
        start_time: datetime,
        end_time: datetime,
    ) -> pd.DataFrame:
        """Fetch GPS trajectory. Returns DataFrame[timestamp, lat, lon, x, y]."""


# ---------------------------------------------------------------------------
# Concrete implementations
# ---------------------------------------------------------------------------

class SamsaraProvider(FleetProvider):
    def get_fleet_vehicles(self, business_id):
        return samsara.get_fleet_vehicles(business_id)

    def request_video(self, vehicle_id, start_time, end_time, business_id, dry_run=False):
        return samsara.request_video(vehicle_id, start_time, end_time, business_id, dry_run)

    def get_retrieval_media(self, retrieval_id, business_id):
        return samsara.get_retrieval_media(retrieval_id, business_id)

    def find_matching_video(self, media_items, start_ref, end_ref, business_id=None):
        return samsara.find_matching_video(media_items, start_ref, end_ref)

    def download_video(self, descriptor):
        return samsara.download_video(descriptor)

    def download_descriptor_from_media_item(self, media_item, business_id):
        return media_item.get("urlInfo", {}).get("url")

    def get_trajectory(self, vehicle_id, business_id, start_time, end_time):
        return _get_trajectory_samsara(vehicle_id, business_id, start_time, end_time)


class MotiveProvider(FleetProvider):
    def get_fleet_vehicles(self, business_id):
        return motive.get_fleet_vehicles(business_id)

    def request_video(self, vehicle_id, start_time, end_time, business_id, dry_run=False):
        return motive.request_video(vehicle_id, start_time, end_time, business_id, dry_run)

    def get_retrieval_media(self, retrieval_id, business_id):
        return motive.get_retrieval_media(retrieval_id, business_id)

    def find_matching_video(self, media_items, start_ref, end_ref, business_id=None):
        return motive.find_matching_video(media_items, start_ref, end_ref)

    def download_video(self, descriptor):
        return motive.download_video(descriptor)

    def download_descriptor_from_media_item(self, media_item, business_id):
        return media_item.get("download_url")

    def get_trajectory(self, vehicle_id, business_id, start_time, end_time):
        return _get_trajectory_motive(vehicle_id, business_id, start_time, end_time)


class GeotabProvider(FleetProvider):
    def get_fleet_vehicles(self, business_id):
        return geotab.get_fleet_vehicles(business_id)

    def request_video(self, vehicle_id, start_time, end_time, business_id, dry_run=False):
        return geotab.request_video(vehicle_id, start_time, end_time, business_id, dry_run)

    def get_retrieval_media(self, retrieval_id, business_id):
        return geotab.get_retrieval_media(retrieval_id, business_id)

    def find_matching_video(self, media_items, start_ref, end_ref, business_id=None):
        return geotab.find_matching_video(media_items, start_ref, end_ref, business_id)

    def download_video(self, descriptor):
        return geotab.download_video(descriptor)

    def download_descriptor_from_media_item(self, media_item, business_id):
        return media_item.get("_download_descriptor")

    def get_trajectory(self, vehicle_id, business_id, start_time, end_time):
        return _get_trajectory_geotab(vehicle_id, business_id, start_time, end_time)


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

_PROVIDERS: Dict[str, FleetProvider] = {
    "samsara": SamsaraProvider(),
    "motive": MotiveProvider(),
    "geotab": GeotabProvider(),
}

_DEPLOYMENT_TYPE = os.environ.get("ENVIRONMENT", "development")
_SECRET_PREFIXES = [
    ("samsara", f"projects/1047555208845/secrets/{_DEPLOYMENT_TYPE}-samsara-api-key-"),
    ("motive",  f"projects/1047555208845/secrets/{_DEPLOYMENT_TYPE}-motive-api-key-"),
    ("geotab",  f"projects/1047555208845/secrets/{_DEPLOYMENT_TYPE}-geotab-credentials-"),
]

# Cache: str(business_id) -> provider name
_PROVIDER_CACHE: Dict[str, str] = {}


def _detect_provider(business_id: uuid.UUID) -> str:
    """Probe Secret Manager to determine which fleet provider is configured for this business.

    Checks Samsara, Motive, GeoTab secrets in order and returns the first match.
    Result is cached in memory for the lifetime of the process.

    Raises:
        ValueError: If no provider secret is found for the business.
    """
    bid_str = str(business_id)
    if bid_str in _PROVIDER_CACHE:
        return _PROVIDER_CACHE[bid_str]

    business_name = get_business_name(business_id)
    if not business_name:
        raise ValueError(f"Could not resolve business_name for business_id={business_id}")

    client = secretmanager.SecretManagerServiceClient()
    for provider_name, prefix in _SECRET_PREFIXES:
        secret_path = f"{prefix}{business_name}/versions/latest"
        try:
            client.access_secret_version(name=secret_path)
            logger.info(f"Detected provider '{provider_name}' for business_id={business_id}")
            _PROVIDER_CACHE[bid_str] = provider_name
            return provider_name
        except NotFound:
            continue
        except Exception as exc:
            logger.warning(f"Secret Manager probe failed for {provider_name}/{business_name}: {exc}")
            continue

    raise ValueError(
        f"No fleet provider secret found for business_id={business_id} (business_name={business_name})"
    )


def get_provider(business_id: uuid.UUID) -> FleetProvider:
    """Return the FleetProvider for business_id, detected via Secret Manager."""
    provider_name = _detect_provider(business_id)
    return _PROVIDERS[provider_name]
