"""
GPS Trajectory Analysis and Stop Detection

This script analyzes vehicle GPS trajectories to identify stops vs. moving segments
using DBSCAN spatio-temporal clustering.
"""

import pandas as pd
import numpy as np
from datetime import datetime, timezone
from sklearn.cluster import DBSCAN
import logging

logger = logging.getLogger(__name__)

from src.geo_utils import haversine_distance


def log_points_table(label: str, df, logger_instance=None):
    """Debug-log a numbered table of trajectory points with GPS coords and HH:MM:SS timestamps."""
    log = logger_instance or logger
    if not log.isEnabledFor(logging.DEBUG):
        return
    lines = [f"  {label} ({len(df)}):"]
    for i, (_, pt) in enumerate(df.iterrows()):
        ts_utc = datetime.fromtimestamp(pt["timestamp"], tz=timezone.utc).strftime(
            "%H:%M:%S"
        )
        lines.append(
            f"    {i:3d}  lat={pt['lat']:.6f}  lon={pt['lon']:.6f}  t={ts_utc}"
        )
    log.debug("\n".join(lines))


# Global parameter: minimum stop duration in seconds
# (Stops shorter than this will be filtered out as noise)
MIN_STOP_DURATION_SECONDS = 5

# Global parameter: maximum gap between stops to merge them (in seconds)
STOP_MERGE_GAP_SECONDS = 10

# Global parameter: maximum radius in meters to match work orders to stops
WORK_ORDER_MATCH_RADIUS_METERS = 100


def find_closest_stop_to_work_order(
    stop_summary_df: pd.DataFrame,
    location_lat: float,
    location_long: float,
    match_radius_meters=WORK_ORDER_MATCH_RADIUS_METERS,
):
    """
    Find the trajectory stop that is spatially closest to the work order coordinates.

    Args:
        stop_summary_df: DataFrame with stop summary (from generate_stop_summary)
        location_lat: Work order latitude from message_data
        location_long: Work order longitude from message_data

    Returns:
        dict or None: Stop information if found, None otherwise
    """
    if stop_summary_df.empty:
        return None

    # Calculate distance from work order location to each stop
    distances = []
    for _, stop in stop_summary_df.iterrows():
        distance = haversine_distance(
            location_lat, location_long, stop["avg_lat"], stop["avg_lon"]
        )
        logger.debug(f"Distance from WO to stop {stop['stop_id']}: {distance:.1f}")
        distances.append(distance)

    if not distances:
        return None

    # Find the stop with minimum distance
    min_distance_idx = np.argmin(distances)
    if distances[min_distance_idx] > match_radius_meters:
        logger.debug(
            f"No stops within {match_radius_meters} meters of WO location "
            f"(closest stop {stop_summary_df.iloc[min_distance_idx]['stop_id']} at {distances[min_distance_idx]:.1f}m)"
        )
        return None

    closest_stop = stop_summary_df.iloc[min_distance_idx]
    logger.debug(f"Closest stop to WO location is stop\n{repr(closest_stop)}")
    return {
        "stop_id": int(closest_stop["stop_id"]),
        "start_time": closest_stop["start_time"],
        "end_time": closest_stop["end_time"],
        "avg_lat": float(closest_stop["avg_lat"]),
        "avg_lon": float(closest_stop["avg_lon"]),
        "duration_seconds": float(closest_stop["duration_seconds"]),
        "n_points": int(closest_stop["n_points"]),
        "work_order_id": closest_stop.get("work_order_id"),
        "distance_meters": float(distances[min_distance_idx]),
    }


def detect_stops_dbscan(
    df, eps_meters: float, min_samples: int, temporal_weight: float
):
    """
    Detect stops using DBSCAN clustering on spatio-temporal data.

    Args:
        df: DataFrame with trajectory data
        eps_meters: Epsilon parameter for DBSCAN (spatial threshold in meters)
        min_samples: Minimum number of points to form a cluster
        temporal_weight: Weight for temporal dimension (default: 0.001 s/m,
                        meaning 1000 seconds = 1 meter in clustering space)

    Returns:
        DataFrame with added 'cluster' column (-1 for noise/moving, >=0 for stops)
    """
    logger.debug(
        f"\nRunning DBSCAN with eps={eps_meters}m, min_samples={min_samples}..."
    )

    # Prepare features: [x, y, weighted_time]
    # Time is in seconds, weighted to balance spatial and temporal dimensions
    time_seconds = df["timestamp"] - df["timestamp"].min()
    features = np.column_stack(
        [df["x"].values, df["y"].values, time_seconds * temporal_weight]
    )

    # Run DBSCAN
    dbscan = DBSCAN(eps=eps_meters, min_samples=min_samples)
    df["cluster"] = dbscan.fit_predict(features)

    # Count clusters
    n_clusters = len(set(df["cluster"])) - (1 if -1 in df["cluster"].values else 0)
    if n_clusters == 0:
        logger.debug(f"No stops detected! eps={eps_meters}m, min_samples={min_samples}")
        return None

    n_noise = np.sum(df["cluster"] == -1)
    logger.debug(
        f"{n_clusters} clusters, points in motion: {n_noise}, points stationary: {len(df) - n_noise}"
    )
    return df


def analyze_clustering_quality(df, eps_range=None):
    """
    Analyze different epsilon values to help choose the best parameter.

    Args:
        df: DataFrame with trajectory data
        eps_range: List of epsilon values to test (default: [5, 10, 15, 20, 25, 30])
    """
    if eps_range is None:
        eps_range = [5, 10, 15, 20, 25, 30]

    print("\n" + "=" * 60)
    print("Epsilon Parameter Analysis")
    print("=" * 60)

    for eps in eps_range:
        # Create temporary features
        time_seconds = (df["timestamp_ms"] - df["timestamp_ms"].min()) / 1000.0
        features = np.column_stack(
            [df["x"].values, df["y"].values, time_seconds * 0.001]
        )

        dbscan = DBSCAN(eps=eps, min_samples=3)
        clusters = dbscan.fit_predict(features)

        n_clusters = len(set(clusters)) - (1 if -1 in clusters else 0)
        n_noise = np.sum(clusters == -1)
        n_stops = len(clusters) - n_noise

        print(
            f"eps={eps:2d}m: {n_clusters:3d} stops, "
            f"{n_stops:5d} stop points ({n_stops/len(df)*100:5.1f}%), "
            f"{n_noise:5d} moving points ({n_noise/len(df)*100:5.1f}%)"
        )

    print("=" * 60)


def generate_stop_summary(df):
    """
    Generate summary table of detected stops.

    Args:
        df: DataFrame with cluster assignments

    Returns:
        DataFrame with stop summary (stop_id, start_time, end_time, avg_lat, avg_lon, duration_seconds, n_points, work_order_id)
    """
    if df is None:
        logger.debug(f"Null input to generate_stop_summary")
        return None

    # Filter only stop clusters (exclude noise/moving points with cluster=-1)
    stops = df[df["cluster"] >= 0].copy()

    if len(stops) == 0:
        logger.debug("No stops detected!")
        return None

    # Group by cluster and build stop summaries
    summary = []
    stop_coords = {}  # Maps cluster_id to (avg_lat, avg_lon)

    for cluster_id in sorted(stops["cluster"].unique()):
        cluster_data = stops[stops["cluster"] == cluster_id].sort_values("timestamp")

        start_time = cluster_data["timestamp"].min()
        end_time = cluster_data["timestamp"].max()
        avg_lat = cluster_data["lat"].mean()
        avg_lon = cluster_data["lon"].mean()
        duration = end_time - start_time
        n_points = len(cluster_data)

        stop_coords[cluster_id] = (avg_lat, avg_lon)

        log_points_table(
            f"Stop {cluster_id} ({duration:.1f}s, {n_points} pts)", cluster_data
        )

        summary.append(
            {
                "stop_id": int(cluster_id),
                "start_time": start_time,
                "end_time": end_time,
                "avg_lat": avg_lat,
                "avg_lon": avg_lon,
                "duration_seconds": duration,
                "n_points": n_points,
                "work_order_id": None,
            }
        )

    return pd.DataFrame(summary)


def filter_short_stops(df, min_duration_seconds=MIN_STOP_DURATION_SECONDS):
    """
    Mark stops with duration below threshold as noise (cluster = -1).

    Args:
        df: DataFrame with cluster assignments
        min_duration_seconds: Minimum stop duration in seconds (default: MIN_STOP_DURATION_SECONDS)

    Returns:
        DataFrame with short stops marked as noise
    """
    if df is None:
        logger.debug(f"Null input to filter_short_stops")
        return None

    # Filter only stop clusters (exclude noise/moving points with cluster=-1)
    stops = df[df["cluster"] >= 0].copy()
    if len(stops) == 0:
        logger.debug(f"No stops detected in filter_short_stops")
        return None

    # prepare output
    df_filtered = df.copy()

    # Find clusters with duration below threshold
    short_stop_clusters = set()
    for cluster_id in stops["cluster"].unique():
        cluster_data = stops[stops["cluster"] == cluster_id].sort_values("timestamp")
        start_time = cluster_data["timestamp"].min()
        end_time = cluster_data["timestamp"].max()
        duration = end_time - start_time

        if duration < min_duration_seconds:
            short_stop_clusters.add(cluster_id)
            log_points_table(
                f"Short stop cluster {cluster_id} ({duration:.1f}s < {min_duration_seconds}s)",
                cluster_data,
            )

    # Mark short stops as noise
    if len(short_stop_clusters) > 0:
        mask = df_filtered["cluster"].isin(short_stop_clusters)
        n_points_filtered = mask.sum()
        df_filtered.loc[mask, "cluster"] = -1
        logger.debug(
            f"Marked {len(short_stop_clusters)} short stop clusters ({n_points_filtered} points) as noise"
        )

    return df_filtered


def merge_nearby_stops(df, merge_gap_seconds=STOP_MERGE_GAP_SECONDS):
    """
    Merge stops that overlap in time or are separated by a short duration.

    Args:
        df: DataFrame with cluster assignments
        merge_gap_seconds: Maximum gap between stops to merge them (default: STOP_MERGE_GAP_SECONDS)

    Returns:
        DataFrame with merged stops (clusters reassigned)
    """
    if df is None:
        logger.debug(f"Null input to merge_nearby_stops")
        return None

    # Filter only stop clusters (exclude noise/moving points with cluster=-1)
    stops = df[df["cluster"] >= 0].copy()
    if len(stops) == 0:
        logger.debug(f"No stops detected in merge_nearby_stops")
        return None

    # Get stop intervals (start_time, end_time, cluster_id)
    stop_intervals = []
    for cluster_id in stops["cluster"].unique():
        cluster_data = stops[stops["cluster"] == cluster_id].sort_values("timestamp")
        start_time = cluster_data["timestamp"].min()
        end_time = cluster_data["timestamp"].max()
        stop_intervals.append(
            {"cluster_id": cluster_id, "start_time": start_time, "end_time": end_time}
        )

    # Sort by start time
    stop_intervals.sort(key=lambda x: x["start_time"])

    # Find clusters to merge using union-find approach
    # Two stops should be merged if:
    # 1. They overlap: start1 <= end2 AND start2 <= end1
    # 2. They are close: gap between them <= merge_gap_seconds
    cluster_groups = {}  # Maps cluster_id to group_id
    group_clusters = {}  # Maps group_id to set of cluster_ids

    for i, stop1 in enumerate(stop_intervals):
        cluster_id1 = stop1["cluster_id"]

        # Initialize group for this cluster if not already assigned
        if cluster_id1 not in cluster_groups:
            group_id = len(group_clusters)
            cluster_groups[cluster_id1] = group_id
            group_clusters[group_id] = {cluster_id1}

        group_id1 = cluster_groups[cluster_id1]

        # Check against all subsequent stops
        for j, stop2 in enumerate(stop_intervals[i + 1 :], start=i + 1):
            cluster_id2 = stop2["cluster_id"]

            # Since stops are sorted by start_time, stop1.start <= stop2.start
            # Check if stops overlap: stop1 ends after stop2 starts
            overlap = stop1["end_time"] >= stop2["start_time"]

            # Calculate gap (only if they don't overlap)
            if not overlap:
                gap = stop2["start_time"] - stop1["end_time"]
                is_close = gap <= merge_gap_seconds
            else:
                is_close = True

            if overlap or is_close:
                # Merge clusters
                if cluster_id2 not in cluster_groups:
                    # Add stop2 to stop1's group
                    cluster_groups[cluster_id2] = group_id1
                    group_clusters[group_id1].add(cluster_id2)
                elif cluster_groups[cluster_id2] != group_id1:
                    # Merge two existing groups
                    group_id2 = cluster_groups[cluster_id2]
                    # Move all clusters from group_id2 to group_id1
                    for cid in group_clusters[group_id2]:
                        cluster_groups[cid] = group_id1
                        group_clusters[group_id1].add(cid)
                    # Remove old group
                    del group_clusters[group_id2]

    # Reassign cluster IDs: use the minimum cluster_id in each group as the new cluster_id
    cluster_mapping = {}
    for group_id, cluster_set in group_clusters.items():
        if len(cluster_set) > 1:
            # Multiple clusters to merge - use minimum cluster_id
            new_cluster_id = min(cluster_set)
            for old_cluster_id in cluster_set:
                # Only map if different from new_cluster_id
                if old_cluster_id != new_cluster_id:
                    cluster_mapping[old_cluster_id] = new_cluster_id

    # Apply cluster reassignments
    df_merged = df.copy()
    if cluster_mapping:
        n_merges = len([g for g in group_clusters.values() if len(g) > 1])
        n_clusters_merged = sum(
            len(g) - 1 for g in group_clusters.values() if len(g) > 1
        )

        for old_cluster_id, new_cluster_id in cluster_mapping.items():
            mask = df_merged["cluster"] == old_cluster_id
            df_merged.loc[mask, "cluster"] = new_cluster_id

        logger.debug(
            f"Merged {n_merges} groups of stops ({n_clusters_merged} clusters merged) with overlap or gap <= {merge_gap_seconds} seconds"
        )

    return df_merged
