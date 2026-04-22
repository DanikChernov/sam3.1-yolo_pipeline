#!/usr/bin/env python3
"""
Batch video request script: analyzes Work Orders and trajectories for a route,
detects stops near each WO, and requests videos from Samsara.

Handles multiple vehicle passes by the same WO location, creating separate
artifacts for each pass.

Usage:
    python -m scripts.request_videos -b <business_id> -r <route_id> -d <service_date>
    python -m scripts.request_videos -b <business_id> -r <route_id> -d <service_date> --vehicle-id <id>
    python -m scripts.request_videos -b <business_id> -r <route_id> -d <service_date> --dry-run

Environment Variables:
    DB_CONNECTION_STRING: RW connection string for vision.video_artifacts
    DB_RO_CONNECTION_STRING: RO connection string for hh_core tables
    ENVIRONMENT: deployment type (default: development)
"""

import os
import random
import time
import uuid
import logging
import argparse
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Any, Optional, Tuple

import numpy as np
import pandas as pd
from dotenv import load_dotenv
from tqdm import tqdm

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.exc import OperationalError, DisconnectionError
from tenacity import (
    retry,
    stop_after_attempt,
    wait_exponential,
    retry_if_exception_type,
    before_sleep_log,
)

from src.db import (
    create_video_artifact,
    check_video_artifact_exists,
    update_video_artifact_metadata,
    SessionArtifacts,
)
from src.geo_utils import haversine_distance, parse_geo_location_ewkb
from src.trajectory_stop_detection import (
    detect_stops_dbscan,
    filter_short_stops,
    merge_nearby_stops,
    generate_stop_summary,
    find_closest_stop_to_work_order,
    log_points_table,
)
from src.retrieval_interface_samsara import (
    request_video,
    _get_cached_api_token,
    format_iso_datetime,
    get_fleet_vehicles,
)

import requests

import src.metrics as metrics

# --- Configuration ---
load_dotenv()
GEOFENCE_RADIUS_METERS = 100  # generous circular geofence around WO
TRAJECTORY_HORIZON_METERS = 75  # expand trajectory snippet in each direction
# The gap between trajectory points to consider a new pass; a rather long value
# for now, until we redo this using trajectory indices instead of timestamps (see TODO in segment_passes).
PASS_GAP_SECONDS = 1200  # 20 minutes
PREROLL = 10  # seconds before the service point
POSTROLL = 47  # seconds after the service point (1 minute total per spec)
DBSCAN_EPS_METERS = 10.0
DBSCAN_MIN_SAMPLES = 2
DBSCAN_TEMPORAL_WEIGHT = 0.001

SAMSARA_STATS_URL = "https://api.samsara.com/fleet/vehicles/stats/history"
HTTP_TIMEOUT = 30

LOGS_DIR = "logs"


# Logging config
_console_handler = logging.StreamHandler()
_console_handler.setLevel(logging.WARNING)
_console_handler.setFormatter(
    logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
)
logging.basicConfig(level=logging.DEBUG, handlers=[_console_handler])
logger = logging.getLogger(__name__)

if os.getenv("LOCAL_RUNTIME"):
    _log_dir = os.path.join(os.getcwd(), LOGS_DIR)
    os.makedirs(_log_dir, exist_ok=True)
    _log_filename = os.path.join(_log_dir, f"request_videos_{int(time.time())}.log")
    _file_handler = logging.FileHandler(_log_filename)
    _file_handler.setLevel(logging.DEBUG)
    _file_handler.setFormatter(
        logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
    )
    logging.getLogger().addHandler(_file_handler)
    logger.info(f"Logging to {_log_filename}")


# --- Local DB session for RO queries ---
DB_RO_CONNECTION_STRING = os.getenv("DB_RO_CONNECTION_STRING")
_Session = None
if DB_RO_CONNECTION_STRING:
    _engine = create_engine(DB_RO_CONNECTION_STRING)
    _Session = sessionmaker(autocommit=False, autoflush=False, bind=_engine)

_retry_db = retry(
    stop=stop_after_attempt(5),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    retry=retry_if_exception_type((OperationalError, DisconnectionError)),
    before_sleep=before_sleep_log(logger, logging.WARNING),
)


@_retry_db
def _find_existing_request(
    service_date: str,
    start_time: str,
    end_time: str,
    vehicle_id: str,
) -> Optional[Tuple[uuid.UUID, str, Dict[str, Any], str, str]]:
    """
    Check if a matching video request already exists (not failed) by looking up by service date, vehicle ID, 
    and start/end times within a 1-second tolerance.

    When searching for existing artifacts, we want to ignore ones with negative-terminal status ('failed', 
    'timed-out', or 'requested-old') since those represent requests that were made but did not result in a 
    successful retrieval, and thus should not block us from making a new request for the same WO/pass. This
    basically gives them another chance.

    We also want to ignore artifacts that have a reused_from_artifact_id, since those are already duplicate
    pointers, and we don't want more than one level of indirection.

    Returns (id, status, metadata_json, work_order_id, file_path) of the first match, or None.
    """
    if not SessionArtifacts:
        logger.warning("RW Database not configured, skipping duplicate check.")
        return None

    db = SessionArtifacts()
    try:
        result = db.execute(
            text(
                """
                SELECT id, status, metadata_json, work_order_id, file_path
                FROM vision.video_artifacts
                WHERE service_date = :service_date
                    AND CAST(metadata_json->>'start_time' AS timestamptz)
                        BETWEEN CAST(:start_time AS timestamptz) - INTERVAL '1 second'
                            AND CAST(:start_time AS timestamptz) + INTERVAL '1 second'
                    AND CAST(metadata_json->>'end_time' AS timestamptz)
                        BETWEEN CAST(:end_time AS timestamptz) - INTERVAL '1 second'
                            AND CAST(:end_time AS timestamptz) + INTERVAL '1 second'
                    AND metadata_json->>'vehicle_id' = :vehicle_id
                    AND status not in ('failed', 'timed-out', 'requested-old', 'completed')
                    AND (metadata_json->>'reused_from_artifact_id' IS NULL)
                """
            ),
            {
                "service_date": service_date,
                "start_time": start_time,
                "end_time": end_time,
                "vehicle_id": vehicle_id,
            },
        )
        rows = result.fetchall()
        if not rows:
            return None
        if len(rows) > 1:
            logger.error(
                f"Found {len(rows)} duplicate existing artifacts for "
                f"vehicle_id={vehicle_id}, service_date={service_date}, "
                f"start_time={start_time}, end_time={end_time}: "
                f"{[str(r[0]) for r in rows]}"
            )
        row = rows[0]
        return (row[0], row[1], row[2], str(row[3]), row[4])
    except Exception as e:
        logger.error(f"Error checking for existing request: {e}")
        raise
    finally:
        db.close()


@_retry_db
def get_route_ids_by_date(
    service_date: str, business_id: uuid.UUID
) -> List[Dict[str, Any]]:
    """Query all route IDs with work order counts for a given service date."""
    if not _Session:
        logger.error("RO Database not configured (DB_RO_CONNECTION_STRING missing).")
        return []

    db = _Session()
    try:
        db.execute(
            text(
                f"SELECT set_config('app.current_business_id', '{str(business_id)}', false)"
            )
        )
        result = db.execute(
            text(
                """
                SELECT route_id, count(*) AS num_stops
                FROM hh_core.route_daily_sequence
                WHERE service_date = :service_date
                GROUP BY route_id
                """
            ),
            {"service_date": service_date},
        )
        rows = result.fetchall()
        routes = [{"route_id": str(row[0]), "num_stops": row[1]} for row in rows]
        logger.info(f"Found {len(routes)} routes for date {service_date}")
        return routes
    except Exception as e:
        logger.error(f"Error querying routes for date {service_date}: {e}")
        return []
    finally:
        db.close()


@_retry_db
def get_work_orders_by_route(
    route_id: uuid.UUID, service_date: str, business_id: uuid.UUID
) -> Optional[List[Dict[str, Any]]]:
    """Query all work orders on a route/date with their address GPS coordinates (EWKB)."""
    if not _Session:
        logger.error("RO Database not configured (DB_RO_CONNECTION_STRING missing).")
        return None

    db = _Session()
    try:
        db.execute(
            text(
                f"SELECT set_config('app.current_business_id', '{str(business_id)}', false)"
            )
        )
        query = text(
            """
            SELECT wo.rowid, addr.geo_location
            FROM hh_core.hh_work_order AS wo
            JOIN hh_core.route_daily_sequence AS rds
                ON wo.rowid = rds.work_order_id
            JOIN hh_core.hh_location AS loc
                ON wo.location_id = loc.rowid
            JOIN hh_core.hh_address AS addr
                ON loc.address_id = addr.rowid
            WHERE rds.route_id = :route_id
                AND rds.service_date = :service_date
            ORDER BY rds."sequence"
        """
        )
        result = db.execute(
            query, {"route_id": str(route_id), "service_date": service_date}
        )
        rows = result.fetchall()

        if not rows:
            logger.warning(
                f"No work orders found for route_id={route_id}, date={service_date}"
            )
            return None

        work_orders = []
        for row in rows:
            wo_id = row[0]
            geo_location = row[1]
            if geo_location is None:
                logger.debug(f"Skipping WO {wo_id}: no address geo_location")
                continue
            lat, lon = parse_geo_location_ewkb(geo_location)
            if lat is None or lon is None:
                logger.debug(f"Skipping WO {wo_id}: could not parse geo_location")
                continue
            work_orders.append(
                {
                    "work_order_id": wo_id,
                    "lat": lat,
                    "lon": lon,
                }
            )

        if not work_orders:
            logger.warning(
                f"No valid work orders after filtering for route_id={route_id}"
            )
            return None

        logger.info(f"Found {len(work_orders)} work order(s) for route_id={route_id}")
        return work_orders
    except Exception as e:
        logger.error(f"Error querying work orders: {e}")
        raise
    finally:
        db.close()


def parse_time_range(time_range: str, service_date: str) -> Tuple[datetime, datetime]:
    """Parse a 'HH:MM-HH:MM' time range string into (min_time, max_time) datetimes."""
    parts = time_range.split("-")
    if len(parts) != 2:
        raise ValueError(
            f"Invalid time range format '{time_range}', expected HH:MM-HH:MM"
        )
    start_str = parts[0].strip()
    end_str = parts[1].strip()
    min_time = datetime.fromisoformat(f"{service_date}T{start_str}:00+00:00")
    max_time = datetime.fromisoformat(f"{service_date}T{end_str}:00+00:00")
    return min_time, max_time


def get_trajectory_from_samsara(
    vehicle_id: str,
    business_id: uuid.UUID,
    min_time: datetime,
    max_time: datetime,
) -> pd.DataFrame:
    """Fetch GPS trajectory from Samsara vehicle stats history API.

    Returns a DataFrame with columns: timestamp, lat, lon, x, y
    (same schema as convert_locations_to_dataframe output).
    """
    token = _get_cached_api_token(business_id)
    headers = {"Authorization": f"Bearer {token}"}
    params = {
        "vehicleIds": vehicle_id,
        "startTime": format_iso_datetime(min_time),
        "endTime": format_iso_datetime(max_time),
        "types": "gps",
    }

    response = requests.get(
        SAMSARA_STATS_URL, headers=headers, params=params, timeout=HTTP_TIMEOUT
    )
    if response.status_code != 200:
        logger.error(
            f"Samsara stats API failed ({response.status_code}): {response.text}"
        )
        return pd.DataFrame(columns=["timestamp", "lat", "lon", "x", "y"])

    data = response.json().get("data", [])
    if not data:
        logger.info("No vehicle data returned from Samsara stats API")
        return pd.DataFrame(columns=["timestamp", "lat", "lon", "x", "y"])

    # Parse GPS points from the first (only) vehicle in the response
    vehicle_data = data[0] if data else {}
    gps_points = vehicle_data.get("gps", [])
    logger.debug(
        f"Retrieved {len(gps_points)} GPS points from Samsara for vehicle {vehicle_id}"
    )

    if not gps_points:
        return pd.DataFrame(columns=["timestamp", "lat", "lon", "x", "y"])

    rows = []
    for pt in gps_points:
        lat = pt.get("latitude")
        lon = pt.get("longitude")
        time_str = pt.get("time", "")
        if lat is None or lon is None:
            continue
        try:
            ts = datetime.fromisoformat(time_str.replace("Z", "+00:00"))
        except ValueError:
            continue
        rows.append({"timestamp": ts.timestamp(), "lat": lat, "lon": lon})

    if not rows:
        return pd.DataFrame(columns=["timestamp", "lat", "lon", "x", "y"])

    df = pd.DataFrame(rows).sort_values("timestamp").reset_index(drop=True)

    # Convert lat/lon to UTM (same as convert_locations_to_dataframe)
    from pyproj import Transformer

    mean_lon = df["lon"].mean()
    mean_lat = df["lat"].mean()
    utm_zone = int(np.floor((mean_lon + 180) / 6) + 1)
    hemisphere = "north" if mean_lat >= 0 else "south"
    epsg_code = 32600 + utm_zone if hemisphere == "north" else 32700 + utm_zone
    transformer = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg_code}", always_xy=True)
    x_coords, y_coords = transformer.transform(df["lon"].values, df["lat"].values)
    df["x"] = x_coords
    df["y"] = y_coords

    return df


def filter_points_in_geofence(
    df: pd.DataFrame, wo_lat: float, wo_lon: float, radius_meters: float
) -> pd.DataFrame:
    """Filter trajectory points within a geofence radius of the WO location."""
    distances = df.apply(
        lambda row: haversine_distance(wo_lat, wo_lon, row["lat"], row["lon"]),
        axis=1,
    )
    return df[distances <= radius_meters].copy()


def segment_passes(df: pd.DataFrame, gap_seconds: float) -> List[pd.DataFrame]:
    """
    Segment trajectory points into separate passes based on time gaps.
    Points separated by more than gap_seconds are considered different passes.

    TODO: A more robust method would be to keep the indices of the points in the df
    argument from within full_df in the calling function, and use non-consecutive
    breaks in them to as different passes. Leaving this for future improvement, if
    that becomes needed.
    """
    if df.empty:
        return []

    df_sorted = df.sort_values("timestamp").reset_index(drop=True)
    passes = []
    current_pass_start = 0

    for i in range(1, len(df_sorted)):
        if (
            df_sorted.iloc[i]["timestamp"] - df_sorted.iloc[i - 1]["timestamp"]
            > gap_seconds
        ):
            passes.append(df_sorted.iloc[current_pass_start:i].copy())
            current_pass_start = i

    # Add the last pass
    passes.append(df_sorted.iloc[current_pass_start:].copy())
    return passes


def expand_trajectory_horizon(
    full_df: pd.DataFrame,
    geofence_df: pd.DataFrame,
    wo_lat: float,
    wo_lon: float,
    horizon_meters: float,
) -> pd.DataFrame:
    """
    Expand the geofence-filtered trajectory by walking along the full trajectory
    forward and backward from the point closest to the WO, accumulating path
    distance until horizon_meters is reached in each direction.

    This captures the approach and departure trajectory around the WO.
    """
    if geofence_df.empty:
        return geofence_df

    # TODO: consider doing this once and storing outside of this f-n, for the whole run
    full_sorted = full_df.sort_values("timestamp").reset_index(drop=True)

    # Find the point in geofence_df closest to the WO
    geo_dists = geofence_df.apply(
        lambda row: haversine_distance(wo_lat, wo_lon, row["lat"], row["lon"]),
        axis=1,
    )
    closest_ts = geofence_df.loc[geo_dists.idxmin(), "timestamp"]

    # Find that point's index in full_sorted
    center_idx = (full_sorted["timestamp"] - closest_ts).abs().idxmin()

    # Walk backward, accumulating path distance along the trajectory
    backward_indices = [center_idx]
    accum = 0.0
    for i in range(center_idx - 1, -1, -1):
        seg_dist = haversine_distance(
            full_sorted.at[i + 1, "lat"],
            full_sorted.at[i + 1, "lon"],
            full_sorted.at[i, "lat"],
            full_sorted.at[i, "lon"],
        )
        accum += seg_dist
        if accum > horizon_meters:
            break
        backward_indices.append(i)

    # Walk forward, accumulating path distance along the trajectory
    forward_indices = []
    accum = 0.0
    for i in range(center_idx + 1, len(full_sorted)):
        seg_dist = haversine_distance(
            full_sorted.at[i - 1, "lat"],
            full_sorted.at[i - 1, "lon"],
            full_sorted.at[i, "lat"],
            full_sorted.at[i, "lon"],
        )
        accum += seg_dist
        if accum > horizon_meters:
            break
        forward_indices.append(i)

    all_indices = sorted(set(backward_indices + forward_indices))
    return full_sorted.iloc[all_indices].reset_index(drop=True)


def find_closest_trajectory_point(
    df: pd.DataFrame, wo_lat: float, wo_lon: float
) -> Optional[Dict]:
    """Find the trajectory point closest to the WO location."""
    if df.empty:
        return None

    distances = df.apply(
        lambda row: haversine_distance(wo_lat, wo_lon, row["lat"], row["lon"]),
        axis=1,
    )
    min_idx = distances.idxmin()
    closest = df.loc[min_idx]
    return {
        "timestamp": closest["timestamp"],
        "lat": closest["lat"],
        "lon": closest["lon"],
        "distance_meters": distances[min_idx],
    }


def detect_stop_service_point(
    expanded_df: pd.DataFrame,
    wo_lat: float,
    wo_lon: float,
    work_order_id: str,
    pass_idx: int,
) -> Tuple[bool, Optional[float]]:
    """
    Run DBSCAN stop detection on an expanded trajectory snippet and return the
    service point timestamp closest to the WO.

    Returns (stop_detected, service_point_time) where service_point_time is an
    epoch float or None if no service point could be determined.
    """
    snippet_df = detect_stops_dbscan(
        expanded_df.copy(),
        eps_meters=DBSCAN_EPS_METERS,
        min_samples=DBSCAN_MIN_SAMPLES,
        temporal_weight=DBSCAN_TEMPORAL_WEIGHT,
    )

    if snippet_df is not None:
        snippet_df = filter_short_stops(snippet_df)
    if snippet_df is not None:
        snippet_df = merge_nearby_stops(snippet_df)
    if snippet_df is not None:
        stop_summary = generate_stop_summary(snippet_df)
        logger.debug(f"\n{repr(stop_summary)}")
        if stop_summary is not None and not stop_summary.empty:
            closest_stop = find_closest_stop_to_work_order(stop_summary, wo_lat, wo_lon)
            logger.debug(f"Closest stop to WO {work_order_id}:\n{repr(closest_stop)}")
            if closest_stop:
                service_point_time = closest_stop["start_time"]
                logger.info(
                    f"WO {work_order_id} pass {pass_idx}: stop detected at "
                    f"{datetime.fromtimestamp(service_point_time, tz=timezone.utc).isoformat()}, "
                    f"duration={closest_stop['duration_seconds']:.1f}s, "
                    f"distance={closest_stop.get('distance_meters', 0):.1f}m"
                )
                return True, service_point_time

    return False, None


# ── Debug visualization ───────────────────────────────────────────────────────

EARTH_CIRCUMFERENCE_METERS = 40_075_017  # Web Mercator at equator

PASS_COLORS = [
    "#e6194b",
    "#3cb44b",
    "#4363d8",
    "#f58231",
    "#911eb4",
    "#42d4f4",
    "#f032e6",
    "#bfef45",
]


def _auto_zoom(bounds) -> int:
    x_min, y_min, x_max, y_max = bounds
    max_extent = max(x_max - x_min, y_max - y_min)
    if max_extent <= 0:
        return 15
    import math

    zoom = math.log2(EARTH_CIRCUMFERENCE_METERS / max_extent)
    return max(0, min(19, int(zoom) + 4))


def _to_mercator(lats, lons):
    """Convert lat/lon arrays to Web Mercator x/y via geopandas."""
    import geopandas as gpd
    from shapely.geometry import Point

    gdf = gpd.GeoDataFrame(
        geometry=[Point(lon, lat) for lat, lon in zip(lats, lons)],
        crs="EPSG:4326",
    ).to_crs("EPSG:3857")
    return gdf.geometry.x.values, gdf.geometry.y.values


def visualize_work_order(
    wo_data: Dict,
    passes: List[pd.DataFrame],
    service_points: List[Dict],
    output_path: Optional[str] = None,
):
    """
    Debug plot for a single WO: passes as colored dotted lines, service points
    with time callouts, WO location as a purple circle.
    """
    import matplotlib
    import matplotlib.pyplot as plt
    import contextily as ctx

    if output_path:
        matplotlib.use("Agg")
    else:
        matplotlib.use("MacOSX")

    wo_lat, wo_lon = wo_data["lat"], wo_data["lon"]
    wo_x, wo_y = _to_mercator([wo_lat], [wo_lon])

    fig, ax = plt.subplots(figsize=(14, 10))

    all_xs, all_ys = list(wo_x), list(wo_y)

    for idx, pass_df in enumerate(passes):
        color = PASS_COLORS[idx % len(PASS_COLORS)]
        xs, ys = _to_mercator(pass_df["lat"].values, pass_df["lon"].values)
        all_xs.extend(xs)
        all_ys.extend(ys)

        ax.plot(
            xs,
            ys,
            ".-",
            color=color,
            linewidth=1.5,
            markersize=3,
            alpha=0.85,
            label=f"Pass {idx}",
            zorder=3,
        )
        # start / end markers
        ax.plot(
            xs[0],
            ys[0],
            "o",
            color=color,
            markersize=7,
            markeredgewidth=1,
            markeredgecolor="white",
            zorder=5,
        )
        ax.plot(
            xs[-1],
            ys[-1],
            "s",
            color=color,
            markersize=7,
            markeredgewidth=1,
            markeredgecolor="white",
            zorder=5,
        )

        # Timestamp callouts on every trajectory point (randomized placement)
        sorted_pass = pass_df.sort_values("timestamp")
        sorted_ts_vals = sorted_pass["timestamp"].values
        sorted_xs, sorted_ys = _to_mercator(
            sorted_pass["lat"].values, sorted_pass["lon"].values
        )
        for pi in range(len(sorted_ts_vals)):
            t_label = datetime.fromtimestamp(
                float(sorted_ts_vals[pi]), tz=timezone.utc
            ).strftime("%H:%M:%S")
            x_off = random.uniform(-60, 60)
            y_off = random.uniform(-60, 60)
            ax.annotate(
                t_label,
                xy=(sorted_xs[pi], sorted_ys[pi]),
                xytext=(x_off, y_off),
                textcoords="offset points",
                fontsize=6,
                color=color,
                bbox=dict(
                    boxstyle="round,pad=0.2",
                    facecolor="white",
                    edgecolor=color,
                    alpha=0.75,
                    linewidth=0.5,
                ),
                arrowprops=dict(arrowstyle="-", color=color, lw=0.5),
                zorder=4,
            )

        # Report time delta stats for this pass
        sorted_ts = sorted_pass["timestamp"].values
        if len(sorted_ts) > 1:
            deltas = np.diff(np.asarray(sorted_ts, dtype=float))
            logger.debug(
                f"  Pass {idx}: {len(sorted_ts)} points, "
                f"avg Δt={np.mean(deltas):.1f}s, std Δt={np.std(deltas):.1f}s"
            )
        else:
            logger.debug(f"  Pass {idx}: {len(sorted_ts)} point(s), no time deltas")

    # Service point markers + callouts
    for sp in service_points:
        sp_time = sp["time"]
        sp_pass = sp["pass_idx"]
        color = PASS_COLORS[sp_pass % len(PASS_COLORS)]

        # Find the row in the pass closest to service_point_time
        pass_df = passes[sp_pass]
        closest_idx = (pass_df["timestamp"] - sp_time).abs().idxmin()
        row = pass_df.loc[closest_idx]
        sx, sy = _to_mercator([row["lat"]], [row["lon"]])

        marker = "*" if sp["stop_detected"] else "D"
        ax.plot(
            sx[0],
            sy[0],
            marker,
            color=color,
            markersize=14,
            markeredgewidth=1.2,
            markeredgecolor="white",
            zorder=6,
        )

        time_label = datetime.fromtimestamp(sp_time, tz=timezone.utc).strftime(
            "%H:%M:%S"
        )
        label_text = (
            f"{time_label}\n({'stop' if sp['stop_detected'] else 'closest pt'})"
        )
        ax.annotate(
            label_text,
            xy=(sx[0], sy[0]),
            xytext=(30, 30),
            textcoords="offset points",
            fontsize=7,
            fontweight="bold",
            color=color,
            bbox=dict(
                boxstyle="round,pad=0.3",
                facecolor="white",
                edgecolor=color,
                alpha=0.85,
                linewidth=0.8,
            ),
            arrowprops=dict(arrowstyle="->", color=color, lw=1),
            zorder=7,
        )

    # WO location
    purple = "#7B2FBE"
    ax.plot(
        wo_x[0],
        wo_y[0],
        "o",
        color=purple,
        markersize=14,
        markeredgewidth=1.5,
        markeredgecolor="white",
        zorder=8,
        label="WO location",
    )
    wo_label = str(wo_data["work_order_id"])[:8]
    ax.annotate(
        wo_label,
        xy=(wo_x[0], wo_y[0]),
        xytext=(0, -18),
        textcoords="offset points",
        fontsize=9,
        fontweight="bold",
        color=purple,
        ha="center",
        va="top",
        zorder=9,
    )

    # Basemap
    all_xs_arr = np.array(all_xs)
    all_ys_arr = np.array(all_ys)
    bounds = (all_xs_arr.min(), all_ys_arr.min(), all_xs_arr.max(), all_ys_arr.max())
    zoom = _auto_zoom(bounds)
    try:
        ctx.add_basemap(
            ax,
            source=ctx.providers.OpenStreetMap.Mapnik,
            zoom=zoom,
            attribution_size=6,
            alpha=1.0,
        )
    except Exception as e:
        logger.warning(f"Could not add basemap: {e}")

    ax.set_xlabel("Easting (m)")
    ax.set_ylabel("Northing (m)")
    ax.set_aspect("equal")
    fig.suptitle(
        f"WO {wo_data['work_order_id']}  —  {len(passes)} pass(es)",
        fontsize=13,
        fontweight="bold",
    )
    ax.set_title(
        "Star = stop detected | Diamond = closest point | Purple = WO",
        fontsize=9,
        color="gray",
    )
    ax.legend(loc="upper right", fontsize=8, framealpha=0.85)
    plt.tight_layout()

    if output_path:
        plt.savefig(output_path, dpi=150, bbox_inches="tight")
        logger.info(f"Debug plot saved to {output_path}")
    else:
        plt.show()
    plt.close(fig)


def visualize_overview(
    full_df: pd.DataFrame,
    work_orders: List[Dict],
    output_path: Optional[str] = None,
    auto_zoom_to_trajectory: bool = True,
):
    """
    Overview debug plot: full trajectory with all WO locations overlaid.
    Shown before per-WO processing begins.
    """
    import matplotlib
    import matplotlib.pyplot as plt
    import contextily as ctx

    if output_path:
        matplotlib.use("Agg")
    else:
        matplotlib.use("MacOSX")

    fig, ax = plt.subplots(figsize=(16, 11))

    # Plot full trajectory
    traj_xs, traj_ys = _to_mercator(full_df["lat"].values, full_df["lon"].values)
    ax.plot(
        traj_xs,
        traj_ys,
        ".-",
        color="#1f77b4",
        linewidth=1.2,
        markersize=3,
        alpha=0.85,
        label=f"Trajectory ({len(full_df)} pts)",
        zorder=3,
    )
    # Start / end markers
    ax.plot(
        traj_xs[0],
        traj_ys[0],
        "o",
        color="#1f77b4",
        markersize=9,
        markeredgewidth=1.2,
        markeredgecolor="white",
        zorder=5,
    )
    ax.plot(
        traj_xs[-1],
        traj_ys[-1],
        "s",
        color="#1f77b4",
        markersize=9,
        markeredgewidth=1.2,
        markeredgecolor="white",
        zorder=5,
    )

    # WO locations (batch convert)
    purple = "#7B2FBE"
    wo_lats = [wo["lat"] for wo in work_orders]
    wo_lons = [wo["lon"] for wo in work_orders]
    wo_xs, wo_ys = _to_mercator(wo_lats, wo_lons)
    for i, wo in enumerate(work_orders):
        ax.plot(
            wo_xs[i],
            wo_ys[i],
            "o",
            color=purple,
            markersize=12,
            markeredgewidth=1.5,
            markeredgecolor="white",
            zorder=6,
            label="Work Orders" if i == 0 else "_nolegend_",
        )
        wo_label = str(wo["work_order_id"])[:8]
        ax.annotate(
            wo_label,
            xy=(wo_xs[i], wo_ys[i]),
            xytext=(0, -16),
            textcoords="offset points",
            fontsize=6,
            fontweight="bold",
            color=purple,
            ha="center",
            va="top",
            zorder=7,
        )

    # Basemap
    all_xs = np.concatenate([traj_xs, wo_xs])
    all_ys = np.concatenate([traj_ys, wo_ys])
    bounds = (all_xs.min(), all_ys.min(), all_xs.max(), all_ys.max())
    zoom = _auto_zoom(bounds)
    try:
        ctx.add_basemap(
            ax,
            source=ctx.providers.OpenStreetMap.Mapnik,
            zoom=zoom,
            attribution_size=6,
            alpha=1.0,
        )
    except Exception as e:
        logger.warning(f"Could not add basemap: {e}")

    if auto_zoom_to_trajectory:
        margin = 0.05  # 5% padding
        tx_arr = np.asarray(traj_xs, dtype=float)
        ty_arr = np.asarray(traj_ys, dtype=float)
        x_range = float(tx_arr.max() - tx_arr.min())
        y_range = float(ty_arr.max() - ty_arr.min())
        ax.set_xlim(
            float(tx_arr.min()) - margin * x_range,
            float(tx_arr.max()) + margin * x_range,
        )
        ax.set_ylim(
            float(ty_arr.min()) - margin * y_range,
            float(ty_arr.max()) + margin * y_range,
        )

    ax.set_xlabel("Easting (m)")
    ax.set_ylabel("Northing (m)")
    ax.set_aspect("equal")
    fig.suptitle(
        f"Route Overview  —  {len(work_orders)} WOs, {len(full_df)} trajectory points",
        fontsize=13,
        fontweight="bold",
    )
    ax.set_title(
        "Circle = start | Square = end | Purple = Work Orders", fontsize=9, color="gray"
    )
    ax.legend(loc="upper right", fontsize=8, framealpha=0.85)
    plt.tight_layout()

    if output_path:
        plt.savefig(output_path, dpi=150, bbox_inches="tight")
        logger.info(f"Overview plot saved to {output_path}")
    else:
        plt.show()
    plt.close(fig)


def process_work_order(
    wo_data: Dict,
    full_df: pd.DataFrame,
    business_id: str,
    route_id: str,
    service_date: str,
    vehicle_id: str,
    dry_run: bool = False,
    geofence_radius: float = GEOFENCE_RADIUS_METERS,
    debug_plot: Optional[str] = None,
) -> List[Dict]:
    """
    Process a single work order: find stops/passes, request videos, create artifacts.

    Args:
        debug_plot: If set, save a debug visualization to this path (or "show" to display).

    Returns a list of result dicts with status info for each video requested.
    """
    work_order_id = wo_data["work_order_id"]
    wo_lat = wo_data["lat"]
    wo_lon = wo_data["lon"]

    results = []
    viz_passes: List[pd.DataFrame] = []
    viz_service_points: List[Dict] = []

    # Step 1: Filter trajectory points within WO geofence
    geofence_points = filter_points_in_geofence(
        full_df, wo_lat, wo_lon, geofence_radius
    )

    if geofence_points.empty:
        logger.debug(
            f"WO {work_order_id}: no trajectory points within {geofence_radius}m geofence, skipping"
        )
        return [
            {
                "work_order_id": work_order_id,
                "status": "skipped",
                "reason": "no_trajectory_in_geofence",
            }
        ]

    log_points_table("Geofence points", geofence_points, logger)

    # Step 2: Segment into separate passes
    passes = segment_passes(geofence_points, PASS_GAP_SECONDS)
    logger.info(
        f"WO {work_order_id}: {len(geofence_points)} points in geofence, {len(passes)} pass(es)"
    )

    for pass_idx, pass_df in enumerate(passes):
        # Step 3: Expand trajectory horizon
        expanded_df = expand_trajectory_horizon(
            full_df, pass_df, wo_lat, wo_lon, TRAJECTORY_HORIZON_METERS
        )

        if len(expanded_df) < DBSCAN_MIN_SAMPLES:
            # Not enough points for DBSCAN, ignore this segment
            logger.info(
                f"WO {work_order_id} pass {pass_idx}: not enough points after expansion ({len(expanded_df)}), skipping"
            )
            results.append(
                {
                    "work_order_id": work_order_id,
                    "pass": pass_idx,
                    "status": "skipped",
                    "reason": f"not enough points: {len(expanded_df)}",
                }
            )
            continue

        # Step 4: Run stop detection on the expanded snippet
        stop_detected, service_point_time = detect_stop_service_point(
            expanded_df,
            wo_lat,
            wo_lon,
            work_order_id,
            pass_idx,
        )
        # Fallback: use closest trajectory point if no stop found
        if not stop_detected:
            closest_point = find_closest_trajectory_point(expanded_df, wo_lat, wo_lon)
            if closest_point:
                logger.info(
                    f"WO {work_order_id} pass {pass_idx}: no stop detected, "
                    f"using closest point at {datetime.fromtimestamp(closest_point['timestamp'], tz=timezone.utc).isoformat()}"
                )
                service_point_time = closest_point["timestamp"]
            else:
                logger.info(
                    f"WO {work_order_id} pass {pass_idx}: unable to detect closest point, skipping"
                )

        if service_point_time is None:
            results.append(
                {
                    "work_order_id": work_order_id,
                    "pass": pass_idx,
                    "status": "skipped",
                    "reason": "no_service_point",
                }
            )
            continue

        # Collect visualization data
        viz_passes.append(expanded_df)
        viz_service_points.append(
            {
                "time": service_point_time,
                "pass_idx": len(viz_passes) - 1,
                "stop_detected": stop_detected,
            }
        )

        # Compute distance from WO to the service point
        sp_row_idx = (expanded_df["timestamp"] - service_point_time).abs().idxmin()
        sp_row = expanded_df.loc[sp_row_idx]
        service_point_distance_m = haversine_distance(
            wo_lat, wo_lon, sp_row["lat"], sp_row["lon"]
        )
        logger.debug(
            f"WO {work_order_id} pass {pass_idx}: service point distance = {service_point_distance_m:.1f}m"
        )

        # Step 5: Calculate video time range
        service_dt = datetime.fromtimestamp(service_point_time, tz=timezone.utc)
        video_start = service_dt - timedelta(seconds=PREROLL)
        video_end = service_dt + timedelta(seconds=POSTROLL)
        start_time_iso = video_start.isoformat()
        end_time_iso = video_end.isoformat()

        # Step 6: Build file_path with vehicle ID and pass number
        file_path = f"videos/{business_id}/{service_date}/{work_order_id}/{vehicle_id}_{int(service_point_time)}.mp4"
        logger.debug(f"file_path for WO {work_order_id} pass {pass_idx}: {file_path}")

        # Step 7: Create artifact record
        message_data = {
            "work_order_id": str(work_order_id),
            "business_id": str(business_id),
            "route_id": str(route_id),
            "account_id": str(business_id),
            "service_date": service_date,
            "file_path": file_path,
            "metadata": {
                "source": "batch_request_videos",
                "type": "stop" if stop_detected else "closest_point",
                "business_id": str(business_id),
                "pass_index": pass_idx,
                "stop_detected": stop_detected,
                "service_point_time": service_dt.isoformat(),
                "service_point_distance": round(service_point_distance_m, 1),
                "service_point_coords": f"{sp_row['lat']:.6f},{sp_row['lon']:.6f}",
                "pass_index": pass_idx,
                "vehicle_id": vehicle_id,
                "start_time": start_time_iso,
                "end_time": end_time_iso,
            },
        }

        if dry_run:
            logger.info(
                f"[DRY RUN] WO {work_order_id} pass {pass_idx}: would request video "
                f"{start_time_iso} -> {end_time_iso}, vehicle={vehicle_id}, stop={stop_detected}"
            )
            results.append(
                {
                    "work_order_id": work_order_id,
                    "pass": pass_idx,
                    "status": "dry_run",
                    "stop_detected": stop_detected,
                    "video_start": start_time_iso,
                    "video_end": end_time_iso,
                }
            )
            continue

        # Step 8: Check for existing matching request before calling Samsara
        existing_artifact = _find_existing_request(
            service_date, start_time_iso, end_time_iso, vehicle_id
        )

        # If an identical artifact already exists for the same WO, skip to avoid duplicate requests and artifacts.
        # A notable exception is if this artifact belongs to a different WO, in which case we need a new artifact
        # (or else this WO may not have any videos associated with it), but we add logic to reuse the existing artifact
        # down below, after we create the new artifact record but before we actually make the Samsara API call, to avoid 
        # duplicate requests in that case.
        if existing_artifact:
            existing_id, existing_status, existing_meta, existing_wo_id, _ = existing_artifact
            if str(existing_wo_id) == str(work_order_id):
                # We may come across existing artifacts in downloaded status, which would be expected if
                # we are re-running this script for a period of time that was already processed. However, if
                # we find artifacts in flight status, that would be strange, so we log a warning. (We already 
                # ruled out negative terminal states in the original query.)
                if existing_status != "downloaded":
                    logger.warning(
                        f"WO {work_order_id} pass {pass_idx}: identical artifact {existing_id} "
                        f"already exists, skipping")
                results.append(
                    {
                        "work_order_id": work_order_id,
                        "pass": pass_idx,
                        "status": "already_exists",
                        "existing_artifact_id": str(existing_id),
                    }
                )
                continue

        row_id = create_video_artifact(message_data)
        if not row_id:
            logger.error(
                f"WO {work_order_id} pass {pass_idx}: failed to create artifact"
            )
            results.append(
                {
                    "work_order_id": work_order_id,
                    "pass": pass_idx,
                    "status": "failed",
                    "reason": "db_error",
                }
            )
            continue

        # This conditional catches cases where there is an existing artifact with a matching 
        # request (same time range & vehicle), but it is associated with a different WO. 
        # In that case we can reuse the existing artifact completely, including the request 
        # data and the file path. 
        # At this point, this artifact status must be in ("downloaded", "requested", or "downloading").
        # We can copy over either status, except "downloading": this means that the duplicate artifact is
        # in transient state of being processed, and we should rather mark the current artifact as "requested"
        # to put it into the processing queue.
        if existing_artifact:
            existing_id, existing_status, _, _, existing_file_path = existing_artifact
            assert(existing_status in ("downloaded", "requested", "downloading"))
            update_video_artifact_metadata(
                row_id,
                status="requested" if existing_status == 'downloading' else existing_status,
                metadata_json={
                    "reused_from_artifact_id": str(existing_id),
                },
                file_path=existing_file_path,
            )
            logger.info(
                f"WO {work_order_id} pass {pass_idx}: reusing existing artifact {existing_id}"
            )
            results.append(
                {
                    "work_order_id": work_order_id,
                    "pass": pass_idx,
                    "status": "reused",
                    "retrieval_id": None,
                    "reused_from": str(existing_id),
                }
            )
            continue

        # Request video from Samsara
        retrieval_id, lowres_retrieval_id, status_code, status_message = request_video(
            vehicle_id,
            start_time_iso,
            end_time_iso,
            business_id=uuid.UUID(business_id),
            dry_run=dry_run,
        )

        requested_at = datetime.now(timezone.utc).isoformat()

        metadata = {}
        if retrieval_id is not None:
            metadata["retrieval_id"] = retrieval_id
        if lowres_retrieval_id is not None:
            metadata["lowres_retrieval_id"] = lowres_retrieval_id
        # using the size of metadata dict as a proxy to see if either of the above succeeded:
        if len(metadata) > 0: 
            metadata["requested_at"] = requested_at
            update_video_artifact_metadata(
                row_id,
                status="requested",
                metadata_json=metadata,
            )
            logger.info(
                f"WO {work_order_id} pass {pass_idx}: video requested, "
                f"retrieval_id={retrieval_id}"
            )
            results.append(
                {
                    "work_order_id": work_order_id,
                    "pass": pass_idx,
                    "status": "requested",
                    "retrieval_id": retrieval_id,
                }
            )
        else:
            error_message = (
                status_message or "Unknown error"
            ) + f" [code {status_code}]"
            update_video_artifact_metadata(
                row_id,
                status="failed",
                metadata_json={
                    "requested_at": requested_at,
                },
                error_message=error_message,
            )
            logger.debug(
                f"WO {work_order_id} pass {pass_idx}: video request failed - {error_message}"
            )
            results.append(
                {
                    "work_order_id": work_order_id,
                    "pass": pass_idx,
                    "status": "failed",
                    "reason": error_message,
                }
            )

    # Debug visualization
    if debug_plot and viz_passes:
        out = None if debug_plot == "show" else debug_plot
        visualize_work_order(wo_data, viz_passes, viz_service_points, output_path=out)

    return results


def main():
    parser = argparse.ArgumentParser(
        description="Batch analyze WOs and trajectories, request videos from Samsara"
    )
    parser.add_argument(
        "-b", "--business-id", type=str, required=True, help="Business UUID"
    )
    parser.add_argument(
        "-r",
        "--route-id",
        type=str,
        default=None,
        help="Route UUID (omit to process all routes for the service date)",
    )
    parser.add_argument(
        "-d",
        "--service-date",
        type=str,
        required=True,
        help="Service date (YYYY-MM-DD)",
    )
    parser.add_argument(
        "--vehicle-id",
        type=str,
        default=os.getenv("VEHICLE_ID"),
        help="Samsara vehicle ID (omit to process all fleet vehicles)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Skip actual API calls and DB writes for video requests",
    )
    parser.add_argument(
        "-t",
        "--time-range",
        type=str,
        required=True,
        help="Trajectory time range as HH:MM-HH:MM (e.g. 06:00-18:00)",
    )
    parser.add_argument(
        "--geofence-radius",
        type=float,
        default=GEOFENCE_RADIUS_METERS,
        help=f"Geofence radius in meters (default: {GEOFENCE_RADIUS_METERS})",
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="Enable debug logging"
    )
    parser.add_argument(
        "--plot-dir",
        type=str,
        default=None,
        help="Save a debug plot per WO to this directory (use 'show' to display interactively)",
    )
    parser.add_argument(
        "--overall-map",
        action="store_true",
        help="Show the overall trajectory + WO overview map (requires --plot-dir)",
    )

    args = parser.parse_args()

    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)
        logging.getLogger("matplotlib.font_manager").setLevel(logging.WARNING)
        logging.getLogger("urllib3").setLevel(logging.WARNING)
        logging.getLogger("PIL").setLevel(logging.WARNING)

    geofence_radius = args.geofence_radius

    business_id = args.business_id
    service_date = args.service_date
    vehicle_id = args.vehicle_id

    # Resolve route IDs
    if args.route_id:
        route_ids = [args.route_id]
    else:
        route_info = get_route_ids_by_date(service_date, uuid.UUID(business_id))
        if not route_info:
            logger.error(f"No routes found for date {service_date}")
            return 1
        route_ids = [r["route_id"] for r in route_info]
        for r in route_info:
            logger.info(f"  Route {r['route_id']}: {r['num_stops']} stops")

    # Resolve vehicle IDs
    min_time, max_time = parse_time_range(args.time_range, service_date)
    logger.info(
        f"Trajectory time range: {min_time.isoformat()} - {max_time.isoformat()}"
    )

    if vehicle_id:
        vehicle_ids = [vehicle_id]
    else:
        fleet = get_fleet_vehicles(uuid.UUID(business_id))
        vehicle_ids = [v["id"] for v in fleet]
        logger.info(
            f"No --vehicle-id specified, processing {len(vehicle_ids)} fleet vehicles"
        )

    # Resolve debug_plot dir (only plot when -v is used)
    plot_dir = args.plot_dir if args.verbose else None
    if plot_dir and plot_dir != "show":
        os.makedirs(plot_dir, exist_ok=True)

    grand_requested = 0
    grand_reused = 0
    grand_skipped = 0
    grand_failed = 0
    grand_wo_count = 0

    for route_id in route_ids:
        logger.info(f"### Route {route_id} ###")

        # Get work orders for this route
        work_orders = get_work_orders_by_route(
            uuid.UUID(route_id), service_date, uuid.UUID(business_id)
        )
        if not work_orders:
            logger.info(f"Route {route_id}: no work orders found, skipping")
            continue

        logger.info(f"Route {route_id}: {len(work_orders)} work orders")
        grand_wo_count += len(work_orders)

        for vid in vehicle_ids:
            logger.debug(f"=== Route {route_id} / Vehicle {vid} ===")

            # Per-route/vehicle plot subdirectory
            if plot_dir and plot_dir != "show":
                vid_plot_dir = os.path.join(plot_dir, route_id, vid)
                os.makedirs(vid_plot_dir, exist_ok=True)
            else:
                vid_plot_dir = plot_dir  # None or "show"

            full_df = get_trajectory_from_samsara(
                vid, uuid.UUID(business_id), min_time, max_time
            )
            if full_df.empty:
                logger.info(f"Vehicle {vid}: no trajectory data, skipping")
                continue

            logger.debug(
                f"Vehicle {vid}: {len(full_df)} points, "
                f"time range: {datetime.fromtimestamp(full_df['timestamp'].min()).isoformat()} - "
                f"{datetime.fromtimestamp(full_df['timestamp'].max()).isoformat()}"
            )

            # Overview plot: trajectory + all WO locations
            if plot_dir and args.overall_map:
                overview_path = (
                    None
                    if plot_dir == "show"
                    else os.path.join(vid_plot_dir, "_overview.png")
                )
                visualize_overview(full_df, work_orders, output_path=overview_path)

            cnt_requested = 0
            cnt_reused = 0
            cnt_skipped = 0
            cnt_failed = 0

            for wo_data in tqdm(
                work_orders,
                desc=f"Route {route_id[:8]} / Vehicle {vid}",
                disable=args.verbose,
            ):
                if vid_plot_dir == "show":
                    debug_plot = "show"
                elif vid_plot_dir:
                    debug_plot = os.path.join(
                        vid_plot_dir, f"{wo_data['work_order_id']}.png"
                    )
                else:
                    debug_plot = None

                try:
                    results = process_work_order(
                        wo_data,
                        full_df,
                        business_id,
                        route_id,
                        service_date,
                        vid,
                        dry_run=args.dry_run,
                        geofence_radius=geofence_radius,
                        debug_plot=debug_plot,
                    )
                    for r in results:
                        if r["status"] in ("requested", "dry_run"):
                            cnt_requested += 1
                            metrics.video_batch_request("requested")
                        elif r["status"] == "reused":
                            cnt_reused += 1
                            metrics.video_batch_request("reused")
                        elif r["status"] in ("skipped", "already_exists"):
                            cnt_skipped += 1
                            metrics.video_batch_request("skipped")
                        elif r["status"] == "failed":
                            cnt_failed += 1
                            metrics.video_batch_request("failed")
                except Exception as e:
                    logger.error(
                        f"Error processing WO {wo_data.get('work_order_id')} for vehicle {vid}: {e}",
                        exc_info=True,
                    )
                    cnt_failed += 1

            logger.debug(
                f"Vehicle {vid}: {cnt_requested} requested, "
                f"{cnt_reused} reused, "
                f"{cnt_skipped} skipped, {cnt_failed} failed"
            )
            grand_requested += cnt_requested
            grand_reused += cnt_reused
            grand_skipped += cnt_skipped
            grand_failed += cnt_failed

    # Grand summary
    logger.info(
        f"\nBatch complete ({len(route_ids)} route(s), {len(vehicle_ids)} vehicle(s)): "
        f"{grand_requested} videos requested, "
        f"{grand_reused} reused, "
        f"{grand_skipped} skipped, {grand_failed} failed "
        f"out of {grand_wo_count} work orders"
    )

    return 0


if __name__ == "__main__":
    exit(main())
