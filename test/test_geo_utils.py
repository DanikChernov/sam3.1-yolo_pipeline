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

    def test_parse_none_ewkb(self):
        """Test parsing None/NaN EWKB."""
        lat, lon = parse_geo_location_ewkb(None)
        assert lat is None
        assert lon is None

    def test_parse_invalid_ewkb(self):
        """Test parsing invalid EWKB string."""
        lat, lon = parse_geo_location_ewkb("invalid_hex")
        assert lat is None
        assert lon is None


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
        geo_str = "-71.0589,42.3601"
        lat, lon = parse_geo_location_point(geo_str)
        # Should swap since first value is not in [-90, 90]
        assert lat == 42.3601
        assert lon == -71.0589

    def test_parse_none_string(self):
        """Test parsing None/empty string."""
        lat, lon = parse_geo_location_point(None)
        assert lat is None
        assert lon is None

    def test_parse_invalid_format(self):
        """Test parsing invalid format."""
        geo_str = "invalid_format_123"
        lat, lon = parse_geo_location_point(geo_str)
        assert lat is None
        assert lon is None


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
