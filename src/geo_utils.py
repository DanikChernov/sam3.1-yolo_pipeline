import pandas as pd
import numpy as np
import re
import logging
import random
from datetime import datetime
from typing import List, Dict, Any
from pyproj import Transformer
import struct

logger = logging.getLogger(__name__)

# Earth radius in meters for distance calculations
EARTH_RADIUS_METERS = 6371000
EARTH_CIRCUMFERENCE_METERS = 40075017  # meters at equator in Web Mercator

# Interval between time callouts drawn along the trajectory
TRAJECTORY_LABEL_INTERVAL_MINUTES = 1


def parse_geo_location_ewkb(ewkb_hex: str):
    """
    Parse PostGIS EWKB (Extended Well-Known Binary) point geometry.

    Args:
        ewkb_hex: Hexadecimal string representation of EWKB point

    Returns:
        tuple: (longitude, latitude) in degrees
    """
    if pd.isna(ewkb_hex):
        logger.warning(f"Invalid EWKB string: '{repr(ewkb_hex)}'")
        return None, None

    try:
        ewkb_bytes = bytes.fromhex(ewkb_hex)
        # Extract coordinates (skip first 9 bytes: 1 byte order + 4 geom type + 4 SRID)
        lon, lat = struct.unpack("<dd", ewkb_bytes[9:25])
        return lat, lon
    except Exception as e:
        logger.error(f"Error parsing WKB: {e}")
        return None, None


def parse_geo_location_point(geo_location_str: str):
    """
    Parse geo_location string from database.
    Handles PostGIS POINT format like "POINT(lon lat)" or similar formats.

    Returns:
        tuple: (lat, lon) in degrees
    """
    if not geo_location_str:
        logger.warning(f"Invalid geo_location string: '{repr(geo_location_str)}'")
        return None, None

    # Try to parse PostGIS POINT format: POINT(lon lat) or POINT(lon lat)::geometry
    point_match = re.search(
        r"POINT\s*\(\s*([-\d.]+)\s+([-\d.]+)\s*\)", geo_location_str, re.IGNORECASE
    )
    if point_match:
        lon = float(point_match.group(1))
        lat = float(point_match.group(2))
        return lat, lon

    # Try to parse as comma-separated: "lat,lon" or "lon,lat"
    parts = geo_location_str.strip().split(",")
    if len(parts) == 2:
        try:
            val1, val2 = float(parts[0].strip()), float(parts[1].strip())
            # Assume lat, lon if first value is between -90 and 90
            if -90 <= val1 <= 90:
                return val1, val2
            else:
                return val2, val1  # swap, if lon, lat format
        except ValueError:
            pass

    logger.warning(f"Could not parse geo_location format: {geo_location_str}")
    return None, None


def haversine_distance(lat1, lon1, lat2, lon2):
    """
    Calculate the great circle distance between two points on Earth using Haversine formula.

    Args:
        lat1, lon1: First point coordinates in degrees
        lat2, lon2: Second point coordinates in degrees

    Returns:
        float: Distance in meters
    """

    # Convert to radians
    phi1 = np.radians(lat1)
    phi2 = np.radians(lat2)
    delta_phi = np.radians(lat2 - lat1)
    delta_lambda = np.radians(lon2 - lon1)

    # Haversine formula
    a = (
        np.sin(delta_phi / 2) ** 2
        + np.cos(phi1) * np.cos(phi2) * np.sin(delta_lambda / 2) ** 2
    )
    c = 2 * np.arctan2(np.sqrt(a), np.sqrt(1 - a))

    distance = EARTH_RADIUS_METERS * c
    return distance


logger = logging.getLogger(__name__)


def convert_locations_to_dataframe(locations: List[Dict[str, Any]]):
    """
    Convert driver locations to DataFrame format expected by trajectory_stop_detection.

    Args:
        locations: List of dicts with 'geo_location' and 'location_timestamp'

    Returns:
        pandas.DataFrame with columns: timestamp, lat, lon, x, y
    """
    if not locations:
        return pd.DataFrame(columns=["timestamp", "lat", "lon", "x", "y"])

    data = []
    lats = []
    lons = []

    for loc in locations:
        lat, lon = parse_geo_location_ewkb(loc["geo_location"])
        if lat is None or lon is None:
            continue  # specific warnings are already logged in parse_geo_location

        # Convert unix timestamp (in milliseconds) to seconds since epoch as float (with 3 decimal places for milliseconds)
        timestamp_seconds = float(loc["location_timestamp"]) / 1000.0

        data.append(
            {
                "timestamp": timestamp_seconds,
                "lat": lat,
                "lon": lon,
            }
        )
        lats.append(lat)
        lons.append(lon)

    if not data:
        return pd.DataFrame(columns=["timestamp", "lat", "lon", "x", "y"])

    df = pd.DataFrame(data)
    df = df.sort_values("timestamp").reset_index(drop=True)

    # Determine UTM zone from the data (use mean longitude)
    mean_lon = np.mean(lons)
    mean_lat = np.mean(lats)
    utm_zone = int(np.floor((mean_lon + 180) / 6) + 1)

    # Create transformer from WGS84 to UTM
    # Determine hemisphere (N or S) based on latitude
    hemisphere = "north" if mean_lat >= 0 else "south"
    epsg_code = 32600 + utm_zone if hemisphere == "north" else 32700 + utm_zone

    transformer = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg_code}", always_xy=True)

    # Convert lat/lon to projected coordinates (x, y in meters)
    x_coords, y_coords = transformer.transform(df["lon"].values, df["lat"].values)
    df["x"] = x_coords
    df["y"] = y_coords

    return df


def visualize_trajectory(
    df: pd.DataFrame,
    work_order_id: str,
    work_order_location: tuple[float, float],
    closest_stop: dict | None = None,
    show_plot: bool = False,
    save_plot: bool = True,
    extra_markers: list[dict] | None = None,
    address_markers: list[dict] | None = None,
    stop_markers: list[dict] | None = None,
    clustered_df: pd.DataFrame | None = None,
    title: str | None = None,
    subtitle: str | None = None,
) -> str | None:
    """
    Visualize GPS trajectory with map background, exactly as done in plot_trajectory().

    Args:
        df: DataFrame with trajectory data (must have columns: timestamp, lat, lon)
        work_order_id: Work order ID for title and filename
        message_timestamp: Message timestamp for filename
        output_path: Optional output path for the plot. If None, generates a filename.
        location_lat: Work order latitude (optional)
        location_long: Work order longitude (optional)
        closest_stop: Dictionary with stop information including avg_lat and avg_lon (optional)

    Returns:
        str | None: Path to the saved plot file, or None if not saved / visualization failed
    """
    # Keep worker-friendly non-interactive backend for save-only flows.
    import matplotlib

    if not show_plot:
        matplotlib.use("agg")

    import matplotlib.pyplot as plt
    import contextily as ctx
    import geopandas as gpd
    import math

    if df.empty:
        logger.warning("Cannot visualize empty trajectory DataFrame")
        return None

    logger.info(f"Visualizing trajectory with {len(df)} GPS locations...")

    # Create figure
    fig, ax = plt.subplots(figsize=(15, 10))

    # Create GeoDataFrame for projection
    gdf = gpd.GeoDataFrame(
        df, geometry=gpd.points_from_xy(df.lon, df.lat), crs="EPSG:4326"
    )

    # Convert to Web Mercator for contextily
    gdf = gdf.to_crs("EPSG:3857")

    seen_labels: set[str] = set()

    # Assign a distinct color to each stop
    import matplotlib.cm as cm

    stop_color_map: dict[int, Any] = {}  # full-saturation color for trajectory points
    stop_color_map_light: dict[int, Any] = {}  # lightened color for circle markers
    if stop_markers:
        cmap = cm.get_cmap("tab10")
        for i, marker in enumerate(stop_markers):
            sid = marker.get("stop_id", i)
            r, g, b, a = cmap(i % cmap.N)
            stop_color_map[sid] = (r, g, b, a)
            # Blend 50% towards white to get a lighter shade
            stop_color_map_light[sid] = (
                r + (1 - r) * 0.5,
                g + (1 - g) * 0.5,
                b + (1 - b) * 0.5,
                a,
            )

    # Plot stop centroids as large colored circles (drawn first so everything else overlays on top)
    if stop_markers:
        for i, marker in enumerate(stop_markers):
            lat, lon = marker.get("lat"), marker.get("lon")
            if lat is None or lon is None:
                continue
            sid = marker.get("stop_id", i)
            color = stop_color_map_light.get(sid, "pink")
            label = "Detected Stop"
            point = gpd.GeoDataFrame(
                geometry=gpd.points_from_xy([lon], [lat]),
                crs="EPSG:4326",
            ).to_crs("EPSG:3857")
            ax.plot(
                point.geometry.x,
                point.geometry.y,
                "o",
                color=color,
                markersize=24,
                markeredgewidth=0,
                label=label if label not in seen_labels else "_nolegend_",
                zorder=1,
            )
            seen_labels.add(label)
            start_time = marker.get("start_time")
            duration_seconds = marker.get("duration_seconds", 0)
            duration_minutes = duration_seconds / 60
            start_str = datetime.fromtimestamp(start_time).strftime("%H:%M:%S")
            ax.annotate(
                f"{start_str}\n{duration_minutes:.1f} min",
                xy=(point.geometry.x.iloc[0], point.geometry.y.iloc[0]),
                xytext=(8, 8),
                textcoords="offset points",
                fontsize=6,
                bbox=dict(
                    boxstyle="round,pad=0.3",
                    facecolor=color,
                    edgecolor="gray",
                    alpha=0.8,
                ),
                arrowprops=dict(arrowstyle="-", color="gray", lw=0.8),
                zorder=1,
            )

    # Plot extra markers (e.g. work order locations) so the trajectory renders on top
    if extra_markers:
        for marker in extra_markers:
            lat, lon = marker.get("lat"), marker.get("lon")
            if lat is None or lon is None:
                continue
            label = marker.get("label", "")
            point = gpd.GeoDataFrame(
                geometry=gpd.points_from_xy([lon], [lat]),
                crs="EPSG:4326",
            ).to_crs("EPSG:3857")
            ax.plot(
                point.geometry.x,
                point.geometry.y,
                "*",
                color=marker.get("color", "gray"),
                markersize=marker.get("markersize", 24),
                markeredgewidth=0,
                label=label if label not in seen_labels else "_nolegend_",
                zorder=2,
            )
            seen_labels.add(label)
            annotation = marker.get("annotation")
            if annotation:
                ax.annotate(
                    annotation,
                    xy=(point.geometry.x.iloc[0], point.geometry.y.iloc[0]),
                    xytext=(8, 8),
                    textcoords="offset points",
                    fontsize=6,
                    bbox=dict(
                        boxstyle="round,pad=0.3",
                        facecolor="white",
                        edgecolor="gray",
                        alpha=0.8,
                    ),
                    arrowprops=dict(arrowstyle="-", color="gray", lw=0.8),
                    zorder=2,
                )

    # Plot address geo_location as large green diamonds (between circles and trajectory)
    if address_markers:
        for marker in address_markers:
            lat, lon = marker.get("lat"), marker.get("lon")
            if lat is None or lon is None:
                continue
            label = "Address Location"
            point = gpd.GeoDataFrame(
                geometry=gpd.points_from_xy([lon], [lat]),
                crs="EPSG:4326",
            ).to_crs("EPSG:3857")
            ax.plot(
                point.geometry.x,
                point.geometry.y,
                "D",
                color="goldenrod",
                markersize=12,
                markeredgewidth=0,
                label=label if label not in seen_labels else "_nolegend_",
                zorder=2,
            )
            seen_labels.add(label)

    # Plot trajectory as simple dotted line with markers
    ax.plot(
        gdf.geometry.x,
        gdf.geometry.y,
        ".-",
        color="black",
        linewidth=1,
        markersize=3,
        alpha=0.6,
        label="Vehicle Trajectory",
        zorder=3,
    )

    # Overlay trajectory points belonging to each stop cluster in matching colors
    if clustered_df is not None and stop_color_map:
        for sid, color in stop_color_map.items():
            cluster_pts = clustered_df[clustered_df["cluster"] == sid]
            if cluster_pts.empty:
                continue
            cluster_gdf = gpd.GeoDataFrame(
                cluster_pts,
                geometry=gpd.points_from_xy(cluster_pts["lon"], cluster_pts["lat"]),
                crs="EPSG:4326",
            ).to_crs("EPSG:3857")
            ax.plot(
                cluster_gdf.geometry.x,
                cluster_gdf.geometry.y,
                ".",
                color=color,
                markersize=6,
                zorder=4,
                label="_nolegend_",
            )

    # Draw time callouts along the trajectory at the configured interval
    interval_seconds = TRAJECTORY_LABEL_INTERVAL_MINUTES * 60
    xs = gdf.geometry.x.tolist()
    ys = gdf.geometry.y.tolist()
    last_labeled_ts = None
    for ts, x, y in zip(df["timestamp"], xs, ys):
        if last_labeled_ts is None or (ts - last_labeled_ts) >= interval_seconds:
            ax.annotate(
                datetime.fromtimestamp(ts).strftime("%H:%M:%S"),
                xy=(x, y),
                xytext=(random.uniform(-60, 60), random.uniform(-60, 60)),
                textcoords="offset points",
                fontsize=5,
                bbox=dict(
                    boxstyle="round,pad=0.2",
                    facecolor="lightyellow",
                    edgecolor="gray",
                    alpha=0.8,
                ),
                arrowprops=dict(arrowstyle="-", color="gray", lw=0.5),
                zorder=3,
            )
            last_labeled_ts = ts

    # Plot work order location as large black diamond
    if work_order_location[0] is not None and work_order_location[1] is not None:
        work_order_point = gpd.GeoDataFrame(
            geometry=gpd.points_from_xy(
                [work_order_location[1]], [work_order_location[0]]
            ),
            crs="EPSG:4326",
        ).to_crs("EPSG:3857")
        ax.plot(
            work_order_point.geometry.x,
            work_order_point.geometry.y,
            "o",
            color="blue",
            markersize=10,
            markeredgewidth=0,
            label="Work Order Location",
            zorder=4,
        )

    # Plot nearest detected stop average location as large green cross
    if (
        closest_stop is not None
        and "avg_lat" in closest_stop
        and "avg_lon" in closest_stop
    ):
        stop_point = gpd.GeoDataFrame(
            geometry=gpd.points_from_xy(
                [closest_stop["avg_lon"]], [closest_stop["avg_lat"]]
            ),
            crs="EPSG:4326",
        ).to_crs("EPSG:3857")
        ax.plot(
            stop_point.geometry.x,
            stop_point.geometry.y,
            "+",
            color="green",
            markersize=20,
            markeredgewidth=1,
            label="Nearest Detected Stop",
            zorder=4,
        )

    # Add basemap with high resolution and high contrast
    # Calculate appropriate zoom level and clamp to valid range (0-19)
    try:
        # Calculate zoom level based on data extent
        bounds = gdf.total_bounds
        x_min, y_min, x_max, y_max = bounds

        # Calculate approximate zoom level based on extent
        # Formula: zoom level inversely related to extent
        width = x_max - x_min
        height = y_max - y_min
        max_extent = max(width, height)

        # Rough calculation: higher zoom for smaller extents
        # Earth circumference in Web Mercator at equator is ~40075017 meters
        # Each zoom level halves the extent
        if max_extent > 0:
            # Calculate zoom: log2(earth_circumference / extent)
            zoom_level = math.log2(EARTH_CIRCUMFERENCE_METERS / max_extent)
            # Clamp zoom level to valid range [0, 19]
            zoom_level = max(0, min(19, int(zoom_level)))
        else:
            zoom_level = 19  # Default to max zoom if extent is invalid

        # Add some adjustment for higher detail, but ensure we don't exceed 19
        zoom_adjust = 2
        zoom_level = min(19, zoom_level + zoom_adjust)

        ctx.add_basemap(
            ax,
            source=ctx.providers.OpenStreetMap.Mapnik,
            zoom=zoom_level,
            attribution_size=6,
            alpha=1.0,
        )
    except Exception as e:
        logger.warning(f"Could not add basemap: {e}")
        # Fallback with fixed zoom
        try:
            ctx.add_basemap(
                ax,
                source=ctx.providers.OpenStreetMap.Mapnik,
                zoom=15,
                attribution_size=6,
                alpha=1.0,
            )
        except Exception as e2:
            logger.warning(f"Basemap fallback also failed: {e2}")

    # Set labels and title
    ax.set_xlabel("Longitude")
    ax.set_ylabel("Latitude")
    ax.set_aspect("equal")

    # Convert float timestamps to datetime for formatting
    plot_title = title if title is not None else f"Work Order: {work_order_id}"
    if subtitle:
        fig.suptitle(plot_title, fontsize=13, fontweight="bold")
        ax.set_title(subtitle, fontsize=10, color="gray")
    else:
        ax.set_title(plot_title)

    ax.legend(
        loc="upper right", labelspacing=1.2, handlelength=2, handleheight=2, borderpad=1
    )
    plt.tight_layout()

    output_path = None
    if save_plot:
        output_path = f"trajectory_{work_order_id}.png"
        plt.savefig(output_path, dpi=150, bbox_inches="tight")
        logger.info(f"Trajectory plot saved to: {output_path}")

    if show_plot:
        plt.show()

    plt.close(fig)
    return output_path
