"""
Tests for trajectory_stop_detection module.
"""

import logging
import pytest
import pandas as pd
import numpy as np
from datetime import datetime, timezone
from unittest.mock import patch

from src.trajectory_stop_detection import (
    log_points_table,
    analyze_clustering_quality,
    detect_stops_dbscan,
    filter_short_stops,
    merge_nearby_stops,
    generate_stop_summary,
    find_closest_stop_to_work_order,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

TEMPORAL_WEIGHT = 0.001

def _df_with_clusters(*cluster_specs, n_noise=3):
    """Build a DataFrame with explicit cluster assignments.

    Each cluster_spec is (cluster_id, n_points, start_timestamp, lat, lon).
    """
    rows = []
    for i in range(n_noise):
        rows.append(
            {
                "timestamp": i,
                "lat": 90.0 + i,
                "lon": 0.0 + i,
                "x": float(i * 10000),
                "y": float(i * 10000),
                "cluster": -1,
            }
        )
    for cid, n_pts, start_t, lat, lon in cluster_specs:
        for j in range(n_pts):
            rows.append(
                {
                    "timestamp": float(start_t + j),
                    "lat": lat,
                    "lon": lon,
                    "x": lat * 1000,
                    "y": lon * 1000,
                    "cluster": cid,
                }
            )
    return pd.DataFrame(rows)


def _stop_summary(*stops):
    """Build a stop summary DataFrame from (stop_id, avg_lat, avg_lon) tuples."""
    rows = [
        {
            "stop_id": sid,
            "start_time": 1000.0,
            "end_time": 1030.0,
            "avg_lat": lat,
            "avg_lon": lon,
            "duration_seconds": 30.0,
            "n_points": 10,
        }
        for sid, lat, lon in stops
    ]
    return pd.DataFrame(rows)


class TestLogPointsTable:
    """Tests for log_points_table function."""

    def test_log_points_table_debug_enabled(self):
        """Test logging each trajectory point when the logger is at DEBUG level."""
        log = logging.getLogger("test.log_points_table")
        log.setLevel(logging.DEBUG)
        handler = logging.handlers = logging.StreamHandler()
        log.addHandler(handler)

        df = pd.DataFrame(
            {
                "timestamp": [1000.0, 1005.0],
                "lat": [42.36, 42.361],
                "lon": [-71.05, -71.051],
            }
        )
        log_points_table("Test label", df, log)

    def test_log_points_table_debug_disabled(self):
        """Test returning immediately without iterating when DEBUG is not enabled."""
        log = logging.getLogger("test.log_points_table.quiet")
        log.setLevel(logging.WARNING)

        df = pd.DataFrame(
            {
                "timestamp": [1000.0],
                "lat": [42.36],
                "lon": [-71.05],
            }
        )
        log_points_table("Test label", df, log)

    def test_log_points_table_none_provided(self):
        """Test falling back to the module-level logger when no logger_instance is passed."""
        df = pd.DataFrame(
            {
                "timestamp": [1000.0],
                "lat": [42.36],
                "lon": [-71.05],
            }
        )
        log_points_table("Test label", df)


class TestAnalyzeClusteringQuality:
    """Tests for analyze_clustering_quality function."""

    def test_analyze_clustering_quality_default_eps_range(
        self, capsys
    ):
        """Test printing clustering statistics for each epsilon value in the default range."""
        df = pd.DataFrame(
            {
                "timestamp_ms": [i * 5000 for i in range(20)],
                "x": [float(i) for i in range(20)],
                "y": [0.0] * 20,
            }
        )
        analyze_clustering_quality(df)
        captured = capsys.readouterr()
        assert "Epsilon Parameter Analysis" in captured.out

    def test_analyze_clustering_quality_custom_eps_range(self, capsys):
        """Test using a custom list of epsilon values instead of the default range."""
        df = pd.DataFrame(
            {
                "timestamp_ms": [i * 5000 for i in range(10)],
                "x": [float(i) for i in range(10)],
                "y": [0.0] * 10,
            }
        )
        analyze_clustering_quality(df, eps_range=[3, 7])
        captured = capsys.readouterr()
        assert "eps= 3m" in captured.out or "eps=3m" in captured.out or "eps= 3" in captured.out


class TestDetectStopsDBSCAN:
    """Tests for detect_stops_dbscan function."""

    def test_detect_stops_dbscan_successfully(
        self, sample_trajectory_dataframe
    ):
        """Test detecting a stop cluster from trajectory points that include stationary segments."""
        df = sample_trajectory_dataframe.copy()
        result = detect_stops_dbscan(
            df, eps_meters=10, min_samples=3, temporal_weight=TEMPORAL_WEIGHT
        )
        assert result is not None
        assert "cluster" in result.columns

    def test_detect_stops_dbscan_no_clusters_found(self):
        """Test returning None when DBSCAN finds no stop clusters in an all-moving trajectory."""
        df = pd.DataFrame(
            {
                "timestamp": [float(i * 1000) for i in range(5)],
                "lat": [42.36 + i * 0.1 for i in range(5)],
                "lon": [-71.05 + i * 0.1 for i in range(5)],
                "x": [float(i * 10000) for i in range(5)],
                "y": [float(i * 10000) for i in range(5)],
            }
        )
        result = detect_stops_dbscan(
            df, eps_meters=0.1, min_samples=50, temporal_weight=TEMPORAL_WEIGHT
        )
        assert result is None

    def test_detect_stops_dbscan_cluster_column(self):
        """Test returning a DataFrame annotated with cluster assignments when stops are found."""
        timestamps = [float(i) for i in range(30)]
        lats = [42.36] * 15 + [42.361] * 15
        lons = [-71.05] * 15 + [-71.051] * 15
        df = pd.DataFrame(
            {
                "timestamp": timestamps,
                "lat": lats,
                "lon": lons,
                "x": [lat * 1000 for lat in lats],
                "y": [lon * 1000 for lon in lons],
            }
        )
        result = detect_stops_dbscan(
            df, eps_meters=200, min_samples=3, temporal_weight=TEMPORAL_WEIGHT
        )
        assert result is not None
        assert "cluster" in result.columns

    def test_detect_stops_dbscan_custom_temporal_weight(
        self, sample_trajectory_dataframe
    ):
        """Test using a custom temporal weight to balance spatial vs. time dimensions."""
        df = sample_trajectory_dataframe.copy()
        result = detect_stops_dbscan(
            df, eps_meters=20, min_samples=2, temporal_weight=0.0005
        )
        assert result is not None
        assert "cluster" in result.columns


class TestFilterShortStops:
    """Tests for filter_short_stops function."""

    def test_filter_short_stops_none_input(self):
        """Test returning None when the input DataFrame is None."""
        assert filter_short_stops(None) is None

    def test_filter_short_stops_no_stop_clusters(self):
        """Test returning None when all points are marked as noise (cluster = -1)."""
        df = pd.DataFrame(
            {
                "timestamp": [float(i) for i in range(5)],
                "lat": [42.36] * 5,
                "lon": [-71.05] * 5,
                "x": [0.0] * 5,
                "y": [0.0] * 5,
                "cluster": [-1] * 5,
            }
        )
        assert filter_short_stops(df) is None

    def test_filter_short_stops_marks_short_stop_as_noise(self):
        """Test marking stop clusters whose duration falls below the minimum threshold as noise."""
        df = _df_with_clusters((0, 3, 0.0, 42.36, -71.05))
        result = filter_short_stops(df, min_duration_seconds=60)
        assert result is not None
        remaining = result[result["cluster"] >= 0]
        assert len(remaining) == 0

    def test_filter_short_stops_keeps_long_stop_unchanged(self):
        """Test leaving stop clusters whose duration exceeds the minimum threshold unchanged."""
        df = _df_with_clusters((0, 10, 0.0, 42.36, -71.05))
        result = filter_short_stops(df, min_duration_seconds=5)
        assert result is not None
        remaining = result[result["cluster"] >= 0]
        assert len(remaining) == 10

    def test_filter_short_stops_removes_only_short_clusters(self):
        """Test removing only the short clusters while preserving the longer ones."""
        df = _df_with_clusters(
            (0, 3, 0.0, 42.36, -71.05),
            (1, 70, 100.0, 42.361, -71.051),
        )
        result = filter_short_stops(df, min_duration_seconds=60)
        assert result is not None
        remaining = result[result["cluster"] >= 0]
        assert set(remaining["cluster"].unique()) == {1}


class TestMergeNearbyStops:
    """Tests for merge_nearby_stops function."""

    def test_merge_nearby_stops_none_input(self):
        """Test returning None when the input DataFrame is None."""
        assert merge_nearby_stops(None) is None

    def test_merge_nearby_stops_no_stop_clusters(self):
        """Test returning None when the DataFrame contains only noise points."""
        df = pd.DataFrame(
            {
                "timestamp": [float(i) for i in range(5)],
                "lat": [42.36] * 5,
                "lon": [-71.05] * 5,
                "x": [0.0] * 5,
                "y": [0.0] * 5,
                "cluster": [-1] * 5,
            }
        )
        assert merge_nearby_stops(df) is None

    def test_merge_nearby_stops_merges_overlapping_stops(self):
        """Test merging two stops whose time ranges overlap into a single cluster."""
        df = _df_with_clusters(
            (0, 10, 1000.0, 42.36, -71.05),
            (1, 10, 1005.0, 42.361, -71.051),
        )
        result = merge_nearby_stops(df, merge_gap_seconds=0)
        assert result is not None
        unique_clusters = result[result["cluster"] >= 0]["cluster"].unique()
        assert len(unique_clusters) == 1

    def test_merge_nearby_stops_gap_threshold(self):
        """Test merging two non-overlapping stops whose gap is within merge_gap_seconds."""
        df = _df_with_clusters(
            (0, 5, 1000.0, 42.36, -71.05),
            (1, 5, 1010.0, 42.361, -71.051),
        )
        result = merge_nearby_stops(df, merge_gap_seconds=20)
        assert result is not None
        unique_clusters = result[result["cluster"] >= 0]["cluster"].unique()
        assert len(unique_clusters) == 1

    def test_merge_nearby_stops_keeps_stops_beyond(self):
        """Test leaving stops unchanged when their gap exceeds merge_gap_seconds."""
        df = _df_with_clusters(
            (0, 5, 1000.0, 42.36, -71.05),
            (1, 5, 2000.0, 42.361, -71.051),
        )
        result = merge_nearby_stops(df, merge_gap_seconds=5)
        assert result is not None
        unique_clusters = result[result["cluster"] >= 0]["cluster"].unique()
        assert len(unique_clusters) == 2

    def test_merge_nearby_stops_merges_chained_stops(self):
        """Test merging three clusters where A-B and B-C are each within the gap threshold."""
        df = _df_with_clusters(
            (0, 5, 1000.0, 42.36, -71.05),
            (1, 5, 1008.0, 42.361, -71.051),
            (2, 5, 1016.0, 42.362, -71.052),
        )
        result = merge_nearby_stops(df, merge_gap_seconds=10)
        assert result is not None
        unique_clusters = result[result["cluster"] >= 0]["cluster"].unique()
        assert len(unique_clusters) == 1


class TestGenerateStopSummary:
    """Tests for generate_stop_summary function."""

    def test_generate_stop_summary_none_input(self):
        """Test returning None when the input DataFrame is None."""
        assert generate_stop_summary(None) is None

    def test_generate_stop_summary_no_stop_clusters(self):
        """Test returning None when all DataFrame points are noise (cluster = -1)."""
        df = pd.DataFrame(
            {
                "timestamp": [float(i) for i in range(5)],
                "lat": [42.36] * 5,
                "lon": [-71.05] * 5,
                "x": [0.0] * 5,
                "y": [0.0] * 5,
                "cluster": [-1] * 5,
            }
        )
        assert generate_stop_summary(df) is None

    def test_generate_stop_summary_dataframe_with_columns(self):
        """Test returning a DataFrame with all required summary columns for each stop."""
        df = _df_with_clusters((0, 8, 1000.0, 42.36, -71.05))
        result = generate_stop_summary(df)
        assert result is not None
        assert isinstance(result, pd.DataFrame)
        for col in ("stop_id", "start_time", "end_time", "avg_lat", "avg_lon",
                    "duration_seconds", "n_points"):
            assert col in result.columns

    def test_generate_stop_summary_one_row_per_cluster(self):
        """Test producing exactly one summary row per unique stop cluster."""
        df = _df_with_clusters(
            (0, 5, 1000.0, 42.36, -71.05),
            (1, 5, 2000.0, 42.361, -71.051),
        )
        result = generate_stop_summary(df)
        assert result is not None
        assert len(result) == 2

    def test_generate_stop_summary_correct_avg_lat_lon(self):
        """Test computing correct average coordinates for each stop cluster."""
        df = _df_with_clusters((0, 4, 1000.0, 42.36, -71.05))
        result = generate_stop_summary(df)
        assert result is not None
        assert abs(result.iloc[0]["avg_lat"] - 42.36) < 0.0001
        assert abs(result.iloc[0]["avg_lon"] - (-71.05)) < 0.0001


class TestFindClosestStopToWorkOrder:
    """Tests for find_closest_stop_to_work_order function."""

    def test_find_closest_stop_empty_summary(self):
        """Test returning None when the stop summary DataFrame has no rows."""
        empty = pd.DataFrame(columns=["stop_id", "avg_lat", "avg_lon"])
        assert find_closest_stop_to_work_order(empty, 42.36, -71.05) is None

    def test_find_closest_stop_within_radius(self):
        """Test returning a stop dict when the closest stop is within match_radius_meters."""
        summary = _stop_summary((0, 42.36, -71.05))
        result = find_closest_stop_to_work_order(summary, 42.36, -71.05)
        assert result is not None
        assert result["stop_id"] == 0
        assert "distance_meters" in result

    def test_find_closest_stop_exceeds_radius(self):
        """Test returning None when the nearest stop is farther than match_radius_meters."""
        summary = _stop_summary((0, 0.0, 0.0))
        result = find_closest_stop_to_work_order(
            summary, 42.36, -71.05, match_radius_meters=100
        )
        assert result is None

    def test_find_closest_stop_multiple_stops(self):
        """Test selecting the geographically nearest stop when multiple stops are present."""
        summary = _stop_summary(
            (0, 42.36, -71.05),
            (1, 42.50, -71.05),
        )
        result = find_closest_stop_to_work_order(summary, 42.36, -71.05)
        assert result is not None
        assert result["stop_id"] == 0

    def test_find_closest_stop_expected_fields(self):
        """Test that the returned dict contains all expected fields."""
        summary = _stop_summary((0, 42.36, -71.05))
        result = find_closest_stop_to_work_order(summary, 42.36, -71.05)
        assert result is not None
        for field in ("stop_id", "start_time", "end_time", "avg_lat", "avg_lon",
                      "duration_seconds", "n_points", "distance_meters"):
            assert field in result

    def test_find_closest_stop_iterrows_yields_empty(self):
        """Test returning None when the distances list is empty after iterating stops."""
        summary = _stop_summary((0, 42.36, -71.05))
        with patch.object(pd.DataFrame, "iterrows", return_value=iter([])):
            result = find_closest_stop_to_work_order(summary, 42.36, -71.05)
        assert result is None
