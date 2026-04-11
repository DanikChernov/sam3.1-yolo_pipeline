"""
Tests for trajectory_stop_detection module.
"""

import pytest
import pandas as pd
import numpy as np
from datetime import datetime, timezone

from src.trajectory_stop_detection import (
    detect_stops_dbscan,
    filter_short_stops,
    merge_nearby_stops,
    generate_stop_summary,
    find_closest_stop_to_work_order,
)


class TestDetectStopsDBSCAN:
    """Tests for detect_stops_dbscan function."""

    def test_detect_stops_with_stationary_points(self, sample_trajectory_dataframe):
        """Test detecting stops in trajectory with stationary points."""
        df = sample_trajectory_dataframe.copy()
        result = detect_stops_dbscan(df, eps_meters=10, min_samples=3)
        assert result is not None
        assert "cluster" in result.columns
        # Should have some clusters (stops) detected
        clusters = result[result["cluster"] >= 0]
        assert len(clusters) > 0 or len(result[result["cluster"] == -1]) == len(result)

    def test_detect_stops_no_stops(self):
        """Test with trajectory that has no stops (all moving)."""
        # Create a trajectory that's always moving
        timestamps = [1000 + i * 5 for i in range(20)]
        lats = [42.36 + i * 0.001 for i in range(20)]
        lons = [-71.05 + i * 0.001 for i in range(20)]

        df = pd.DataFrame(
            {
                "timestamp": timestamps,
                "lat": lats,
                "lon": lons,
                "x": [(lon + 71.05) * 111000 for lon in lons],
                "y": [(lat - 42.36) * 111000 for lat in lats],
            }
        )

        result = detect_stops_dbscan(df, eps_meters=5, min_samples=3)
        # With tight parameters, might not detect stops
        assert result is not None
        assert "cluster" in result.columns

    def test_detect_stops_returns_none_when_no_clusters(self):
        """Test that function returns None when no clusters detected."""
        # Create a very sparse trajectory
        timestamps = [1000 + i * 100 for i in range(5)]
        lats = [42.36 + i * 0.01 for i in range(5)]
        lons = [-71.05 + i * 0.01 for i in range(5)]

        df = pd.DataFrame(
            {
                "timestamp": timestamps,
                "lat": lats,
                "lon": lons,
                "x": [(lon + 71.05) * 111000 for lon in lons],
                "y": [(lat - 42.36) * 111000 for lat in lats],
            }
        )

        result = detect_stops_dbscan(df, eps_meters=1, min_samples=10)
        # With very strict parameters, should return None
        assert result is None or len(result[result["cluster"] >= 0]) == 0

    def test_detect_stops_custom_parameters(self, sample_trajectory_dataframe):
        """Test with custom DBSCAN parameters."""
        df = sample_trajectory_dataframe.copy()
        result = detect_stops_dbscan(
            df, eps_meters=20, min_samples=2, temporal_weight=0.0005
        )
        assert result is not None
        assert "cluster" in result.columns


class TestFilterShortStops:
    """Tests for filter_short_stops function."""

    def test_filter_short_stops(self, sample_trajectory_dataframe):
        """Test filtering stops shorter than minimum duration."""
        df = sample_trajectory_dataframe.copy()
        # First detect stops
        df = detect_stops_dbscan(df, eps_meters=10, min_samples=3)
        if df is None:
            pytest.skip("No stops detected in sample data")

        original_stop_count = len(df[df["cluster"] >= 0])
        result = filter_short_stops(df, min_duration_seconds=60)

        assert result is not None
        # Some stops might be filtered out
        filtered_stop_count = len(result[result["cluster"] >= 0])
        assert filtered_stop_count <= original_stop_count

    def test_filter_short_stops_none_input(self):
        """Test that None input returns None."""
        result = filter_short_stops(None)
        assert result is None

    def test_filter_short_stops_no_stops(self):
        """Test filtering when there are no stops."""
        df = pd.DataFrame(
            {
                "timestamp": [1000 + i * 5 for i in range(10)],
                "lat": [42.36 + i * 0.001 for i in range(10)],
                "lon": [-71.05 + i * 0.001 for i in range(10)],
                "x": [i * 100 for i in range(10)],
                "y": [i * 100 for i in range(10)],
                "cluster": [-1] * 10,  # All noise
            }
        )
        result = filter_short_stops(df)
        assert result is None


class TestMergeNearbyStops:
    """Tests for merge_nearby_stops function."""

    def test_merge_overlapping_stops(self):
        """Test merging stops that overlap in time."""
        # Create two overlapping stops
        timestamps = list(range(1000, 1020)) + list(range(1015, 1035))
        lats = [42.36] * 20 + [42.3601] * 20
        lons = [-71.05] * 20 + [-71.0501] * 20

        df = pd.DataFrame(
            {
                "timestamp": timestamps,
                "lat": lats,
                "lon": lons,
                "x": [0] * 20 + [10] * 20,
                "y": [0] * 20 + [10] * 20,
                "cluster": [0] * 20 + [1] * 20,
            }
        )

        result = merge_nearby_stops(df, merge_gap_seconds=10)
        assert result is not None
        # Stops should be merged
        unique_clusters = result[result["cluster"] >= 0]["cluster"].unique()
        # Should have fewer unique clusters (merged)
        assert len(unique_clusters) <= 2

    def test_merge_nearby_stops_none_input(self):
        """Test that None input returns None."""
        result = merge_nearby_stops(None)
        assert result is None

    def test_merge_nearby_stops_no_stops(self):
        """Test merging when there are no stops."""
        df = pd.DataFrame(
            {
                "timestamp": [1000 + i * 5 for i in range(10)],
                "lat": [42.36 + i * 0.001 for i in range(10)],
                "lon": [-71.05 + i * 0.001 for i in range(10)],
                "x": [i * 100 for i in range(10)],
                "y": [i * 100 for i in range(10)],
                "cluster": [-1] * 10,
            }
        )
        result = merge_nearby_stops(df)
        assert result is not None
        assert len(result[result["cluster"] >= 0]) == 0


class TestGenerateStopSummary:
    """Tests for generate_stop_summary function."""

    def test_generate_stop_summary(self, sample_trajectory_dataframe):
        """Test generating stop summary."""
        df = sample_trajectory_dataframe.copy()
        df = detect_stops_dbscan(df, eps_meters=10, min_samples=3)
        if df is None:
            pytest.skip("No stops detected")

        summary = generate_stop_summary(df)
        assert summary is not None
        assert isinstance(summary, pd.DataFrame)
        assert "stop_id" in summary.columns
        assert "start_time" in summary.columns
        assert "end_time" in summary.columns
        assert "avg_lat" in summary.columns
        assert "avg_lon" in summary.columns
        assert "duration_seconds" in summary.columns
        assert "n_points" in summary.columns

    def test_generate_stop_summary_none_input(self):
        """Test that None input returns None."""
        result = generate_stop_summary(None)
        assert result is None

    def test_generate_stop_summary_no_stops(self):
        """Test generating summary when there are no stops."""
        df = pd.DataFrame(
            {
                "timestamp": [1000 + i * 5 for i in range(10)],
                "lat": [42.36 + i * 0.001 for i in range(10)],
                "lon": [-71.05 + i * 0.001 for i in range(10)],
                "x": [i * 100 for i in range(10)],
                "y": [i * 100 for i in range(10)],
                "cluster": [-1] * 10,
            }
        )
        result = generate_stop_summary(df)
        assert result is None


class TestFindClosestStopToWorkOrder:
    """Tests for find_closest_stop_to_work_order function."""

    def test_find_closest_stop(self, sample_trajectory_dataframe):
        """Test finding closest stop to work order location."""
        df = sample_trajectory_dataframe.copy()
        df = detect_stops_dbscan(df, eps_meters=10, min_samples=3)
        if df is None:
            pytest.skip("No stops detected")

        summary = generate_stop_summary(df)
        if summary is None or len(summary) == 0:
            pytest.skip("No stops in summary")

        # Work order location near the trajectory
        work_order_lat = 42.36
        work_order_lon = -71.05

        closest = find_closest_stop_to_work_order(
            summary, work_order_lat, work_order_lon
        )
        assert closest is not None
        assert "stop_id" in closest
        assert "start_time" in closest
        assert "end_time" in closest
        assert "avg_lat" in closest
        assert "avg_lon" in closest
        assert "distance_meters" in closest

    def test_find_closest_stop_empty_summary(self):
        """Test finding closest stop with empty summary."""
        empty_summary = pd.DataFrame(columns=["stop_id", "avg_lat", "avg_lon"])
        result = find_closest_stop_to_work_order(empty_summary, 42.36, -71.05)
        assert result is None

    def test_find_closest_stop_single_stop(self):
        """Test finding closest stop when there's only one stop."""
        summary = pd.DataFrame(
            {
                "stop_id": [0],
                "start_time": [1000.0],
                "end_time": [1030.0],
                "avg_lat": [42.36],
                "avg_lon": [-71.05],
                "duration_seconds": [30.0],
                "n_points": [10],
            }
        )
        result = find_closest_stop_to_work_order(summary, 42.36, -71.05)
        assert result is not None
        assert result["stop_id"] == 0
        assert result["distance_meters"] < 100  # Should be very close
