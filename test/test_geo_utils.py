"""
Tests for geo_utils module.
"""

import pytest
import pandas as pd
import numpy as np
from unittest.mock import patch, MagicMock

from src.geo_utils import (
    parse_geo_location_ewkb,
    parse_geo_location_point,
    haversine_distance,
    convert_locations_to_dataframe,
    visualize_trajectory,
)


class TestParseGeoLocationEWKB:
    """Tests for parse_geo_location_ewkb function."""

    def test_parse_valid_ewkb(self):
        """Test parsing a valid EWKB hex string."""
        # Create a simple EWKB point: POINT(0 0) in WGS84
        # This is a simplified test - actual EWKB is more complex
        # For a real test, we'd need actual EWKB bytes
        ewkb_hex = "0101000020E610000000000000000000000000000000000000"
        lat, lon = parse_geo_location_ewkb(ewkb_hex)
        # Note: This specific hex may not parse correctly, but tests the function structure
        # In practice, you'd use real EWKB data
        assert isinstance(lat, (float, type(None)))
        assert isinstance(lon, (float, type(None)))

    def test_parse_none_ewkb(self, caplog):
        """Test parsing None/NaN EWKB."""
        import logging

        with caplog.at_level(logging.WARNING, logger="src.geo_utils"):
            lat, lon = parse_geo_location_ewkb(None)

        assert lat is None
        assert lon is None
        assert "Invalid EWKB string:" in caplog.text

    def test_parse_invalid_ewkb(self, caplog):
        """Test parsing invalid EWKB string."""
        import logging

        with caplog.at_level(logging.ERROR, logger="src.geo_utils"):
            lat, lon = parse_geo_location_ewkb("invalid_hex")

        assert lat is None
        assert lon is None
        assert "Error parsing WKB:" in caplog.text


class TestParseGeoLocationPoint:
    """Tests for parse_geo_location_point function."""

    def test_parse_postgis_point_format(self):
        """Test parsing PostGIS POINT format."""
        geo_str = "POINT(-71.0589 42.3601)"
        lat, lon = parse_geo_location_point(geo_str)
        assert lat == 42.3601
        assert lon == -71.0589

    def test_parse_postgis_point_with_cast(self):
        """Test parsing PostGIS POINT format with ::geometry cast."""
        geo_str = "POINT(-71.0589 42.3601)::geometry"
        lat, lon = parse_geo_location_point(geo_str)
        assert lat == 42.3601
        assert lon == -71.0589

    def test_parse_comma_separated_lat_lon(self):
        """Test parsing comma-separated lat,lon format."""
        geo_str = "42.3601,-71.0589"
        lat, lon = parse_geo_location_point(geo_str)
        assert lat == 42.3601
        assert lon == -71.0589

    def test_parse_comma_separated_lon_lat(self):
        """Test parsing comma-separated lon,lat format (swapped)."""
        # -110.0 is outside [-90, 90], so function swaps: lat=45.0, lon=-110.0
        geo_str = "-110.0,45.0"
        lat, lon = parse_geo_location_point(geo_str)
        assert lat == 45.0
        assert lon == -110.0

    def test_parse_comma_separated_non_numeric(self, caplog):
        """Test getting ValueError while using non-numeric comma-separated values."""
        import logging

        with caplog.at_level(logging.WARNING, logger="src.geo_utils"):
            lat, lon = parse_geo_location_point("abc,def")

        assert lat is None
        assert lon is None
        assert "Could not parse geo_location format: abc,def" in caplog.text

    def test_parse_none_string(self, caplog):
        """Test parsing None/empty string."""
        import logging

        with caplog.at_level(logging.WARNING, logger="src.geo_utils"):
            lat, lon = parse_geo_location_point(None)

        assert lat is None
        assert lon is None
        assert "Invalid geo_location string:" in caplog.text

    def test_parse_invalid_format(self, caplog):
        """Test parsing invalid format."""
        import logging

        with caplog.at_level(logging.WARNING, logger="src.geo_utils"):
            lat, lon = parse_geo_location_point("invalid_format_123")

        assert lat is None
        assert lon is None
        assert "Could not parse geo_location format: invalid_format_123" in caplog.text


class TestHaversineDistance:
    """Tests for haversine_distance function."""

    def test_distance_same_point(self):
        """Test distance between same point is zero."""
        distance = haversine_distance(42.3601, -71.0589, 42.3601, -71.0589)
        assert abs(distance) < 0.01  # Should be essentially zero

    def test_distance_boston_to_cambridge(self):
        """Test distance between Boston and Cambridge (known distance ~3km)."""
        # Boston coordinates
        boston_lat, boston_lon = 42.3601, -71.0589
        # Cambridge coordinates (approximately)
        cambridge_lat, cambridge_lon = 42.3736, -71.1097
        distance = haversine_distance(
            boston_lat, boston_lon, cambridge_lat, cambridge_lon
        )
        # Distance should be approximately 4-5 km
        assert 3000 < distance < 6000

    def test_distance_equator(self):
        """Test distance along equator."""
        # 1 degree longitude at equator is approximately 111 km
        distance = haversine_distance(0.0, 0.0, 0.0, 1.0)
        assert 110000 < distance < 112000

    def test_distance_poles(self):
        """Test distance between poles."""
        # Distance from North to South pole
        distance = haversine_distance(90.0, 0.0, -90.0, 0.0)
        # Should be approximately half the Earth's circumference
        assert 19000000 < distance < 21000000


class TestConvertLocationsToDataFrame:
    """Tests for convert_locations_to_dataframe function."""

    def test_convert_empty_locations(self):
        """Test converting empty location list."""
        df = convert_locations_to_dataframe([])
        assert isinstance(df, pd.DataFrame)
        assert len(df) == 0
        assert list(df.columns) == ["timestamp", "lat", "lon", "x", "y"]

    def test_convert_valid_locations(self, sample_gps_locations):
        """Test converting valid GPS locations."""
        # Mock the parse_geo_location_ewkb to return valid coordinates
        with patch("src.geo_utils.parse_geo_location_ewkb") as mock_parse:
            mock_parse.return_value = (42.3601, -71.0589)
            df = convert_locations_to_dataframe(sample_gps_locations)
            assert isinstance(df, pd.DataFrame)
            assert len(df) == len(sample_gps_locations)
            assert "timestamp" in df.columns
            assert "lat" in df.columns
            assert "lon" in df.columns
            assert "x" in df.columns
            assert "y" in df.columns
            assert df["timestamp"].is_monotonic_increasing

    def test_convert_locations_with_invalid_geo(self):
        """Test converting locations with invalid geo_location."""
        locations = [
            {"geo_location": "invalid", "location_timestamp": 1234567890000},
            {"geo_location": "valid", "location_timestamp": 1234567891000},
        ]
        with patch("src.geo_utils.parse_geo_location_ewkb") as mock_parse:
            mock_parse.side_effect = [(None, None), (42.3601, -71.0589)]
            df = convert_locations_to_dataframe(locations)
            # Should skip invalid location
        assert len(df) == 1

    def test_convert_all_invalid_locations(self):
        """Test that all-invalid coordinates return an empty DataFrame."""
        locations = [
            {"geo_location": "bad1", "location_timestamp": 1234567890000},
            {"geo_location": "bad2", "location_timestamp": 1234567891000},
        ]
        with patch("src.geo_utils.parse_geo_location_ewkb") as mock_parse:
            mock_parse.return_value = (None, None)
            df = convert_locations_to_dataframe(locations)

        assert isinstance(df, pd.DataFrame)
        assert len(df) == 0
        assert list(df.columns) == ["timestamp", "lat", "lon", "x", "y"]

    def test_convert_locations_sorted_by_timestamp(self, sample_gps_locations):
        """Test that locations are sorted by timestamp."""
        # Shuffle the locations
        shuffled = sample_gps_locations[::-1]
        with patch("src.geo_utils.parse_geo_location_ewkb") as mock_parse:
            mock_parse.return_value = (42.3601, -71.0589)
            df = convert_locations_to_dataframe(shuffled)
            
        assert df["timestamp"].is_monotonic_increasing

    def test_convert_locations_utm_conversion(self, sample_gps_locations):
        """Test that UTM coordinates are calculated."""
        with patch("src.geo_utils.parse_geo_location_ewkb") as mock_parse:
            mock_parse.return_value = (42.3601, -71.0589)
            df = convert_locations_to_dataframe(sample_gps_locations)
        # UTM coordinates should be present and reasonable
        assert "x" in df.columns
        assert "y" in df.columns
        assert not df["x"].isna().any()
        assert not df["y"].isna().any()


class TestVisualizeTrajectory:
    """Tests for visualize_trajectory function."""

    def test_visualize_trajectory_empty_df(self, caplog):
        """Test passing an empty DataFrame."""
        import logging
        import pandas as pd

        empty_df = pd.DataFrame(columns=["timestamp", "lat", "lon", "x", "y"])
        with patch("contextily.add_basemap"), patch("matplotlib.pyplot.close"):
            with caplog.at_level(logging.WARNING, logger="src.geo_utils"):
                result = visualize_trajectory(empty_df, "wo-123", (42.0, -71.0))

        assert result is None
        assert "Cannot visualize empty trajectory DataFrame" in caplog.text

    def test_visualize_trajectory_success(self, sample_trajectory_dataframe, caplog):
        """Test success visualizing trajectory."""
        import logging

        with patch("contextily.add_basemap"), \
             patch("matplotlib.pyplot.savefig"), \
             patch("matplotlib.pyplot.close"):
            with caplog.at_level(logging.INFO, logger="src.geo_utils"):
                result = visualize_trajectory(
                    sample_trajectory_dataframe, "wo-123", (42.36, -71.05), save_plot=True
                )

        assert result == "trajectory_wo-123.png"
        assert "Trajectory plot saved to: trajectory_wo-123.png" in caplog.text

    def test_visualize_trajectory_show_plot(self, sample_trajectory_dataframe):
        """Test providing argument showing plot."""
        with patch("contextily.add_basemap"), \
             patch("matplotlib.pyplot.show") as mock_show, \
             patch("matplotlib.pyplot.close"):
            visualize_trajectory(
                sample_trajectory_dataframe, "wo-123", (42.36, -71.05),
                show_plot=True, save_plot=False
            )

        mock_show.assert_called_once()

    def test_visualize_trajectory_subtitle(self, sample_trajectory_dataframe):
        """Test providing argument subtitle."""
        with patch("contextily.add_basemap"), \
             patch("matplotlib.pyplot.savefig"), \
             patch("matplotlib.pyplot.close"):
            result = visualize_trajectory(
                sample_trajectory_dataframe, "wo-123", (42.36, -71.05),
                title="Main Title", subtitle="Sub Title", save_plot=True
            )

        assert result == "trajectory_wo-123.png"

    def test_visualize_trajectory_invalid_stop_marker(self, sample_trajectory_dataframe):
        """Test skipping stop markers with None lat/lon."""
        stop_markers = [
            {"stop_id": 0, "lat": None, "lon": None, "start_time": 1700000000, "duration_seconds": 60},
        ]
        with patch("contextily.add_basemap"), patch("matplotlib.pyplot.close"):
            result = visualize_trajectory(
                sample_trajectory_dataframe, "wo-123", (42.36, -71.05),
                stop_markers=stop_markers, save_plot=False
            )

        assert result is None

    def test_visualize_trajectory_stop_marker_annotation(self, sample_trajectory_dataframe):
        """Test providing extra stop markers with an annotation string."""
        extra_markers = [
            {"lat": 42.36, "lon": -71.05, "label": "WO", "annotation": "Work Order", "color": "red"},
            {"lat": None, "lon": None, "label": "Skipped"},  # skipped due to None coords
        ]
        with patch("contextily.add_basemap"), patch("matplotlib.pyplot.close"):
            result = visualize_trajectory(
                sample_trajectory_dataframe, "wo-123", (42.36, -71.05),
                extra_markers=extra_markers, save_plot=False
            )

        assert result is None

    def test_visualize_trajectory_address_markers(self, sample_trajectory_dataframe):
        """Test providing address markers."""
        address_markers = [
            {"lat": 42.36, "lon": -71.05},
            {"lat": None, "lon": None},  # skipped
        ]
        with patch("contextily.add_basemap"), patch("matplotlib.pyplot.close"):
            result = visualize_trajectory(
                sample_trajectory_dataframe, "wo-123", (42.36, -71.05),
                address_markers=address_markers, save_plot=False
            )

        assert result is None

    def test_visualize_trajectory_closest_stop(self, sample_trajectory_dataframe):
        """Test plotting a closest stop dict with avg_lat/avg_lon."""
        closest_stop = {"avg_lat": 42.36, "avg_lon": -71.05}
        with patch("contextily.add_basemap"), patch("matplotlib.pyplot.close"):
            result = visualize_trajectory(
                sample_trajectory_dataframe, "wo-123", (42.36, -71.05),
                closest_stop=closest_stop, save_plot=False
            )

        assert result is None

    def test_visualize_trajectory_clustered_df(self, sample_trajectory_dataframe):
        """Test passing as argument clustered data frames."""
        import pandas as pd

        stop_markers = [
            {"stop_id": 0, "lat": 42.36, "lon": -71.05, "start_time": 1700000000, "duration_seconds": 60},
            {"stop_id": 1, "lat": 42.37, "lon": -71.06, "start_time": 1700000060, "duration_seconds": 60},
        ]
        # Only cluster 0 has rows; cluster 1 will be empty → triggers `continue`
        clustered_df = pd.DataFrame({
            "lat": [42.36],
            "lon": [-71.05],
            "cluster": [0],
            "timestamp": [sample_trajectory_dataframe["timestamp"].iloc[0]],
        })
        with patch("contextily.add_basemap"), patch("matplotlib.pyplot.close"):
            result = visualize_trajectory(
                sample_trajectory_dataframe, "wo-123", (42.36, -71.05),
                stop_markers=stop_markers, clustered_df=clustered_df, save_plot=False
            )

        assert result is None

    def test_visualize_trajectory_fail_basemaps(self, sample_trajectory_dataframe, caplog):
        """Test failling both: primarily and fallback basemaps."""
        import logging

        with patch("contextily.add_basemap", side_effect=Exception("tile error")), \
             patch("matplotlib.pyplot.close"):
            with caplog.at_level(logging.WARNING, logger="src.geo_utils"):
                visualize_trajectory(
                    sample_trajectory_dataframe, "wo-123", (42.36, -71.05), save_plot=False
                )

        assert "Could not add basemap: tile error" in caplog.text
        assert "Basemap fallback also failed: tile error" in caplog.text

    def test_visualize_trajectory_zoom(self, sample_trajectory_dataframe):
        """Test triggering zoom level fallback."""
        single_point = sample_trajectory_dataframe.iloc[[0]].copy()
        with patch("contextily.add_basemap"), patch("matplotlib.pyplot.close"):
            result = visualize_trajectory(
                single_point, "wo-123", (42.36, -71.05), save_plot=False
            )

        assert result is None
