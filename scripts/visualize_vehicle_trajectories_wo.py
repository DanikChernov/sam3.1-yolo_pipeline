"""
Visualize GPS trajectory for a single vehicle from a Samsara vehicle stats history JSON,
with optional UTC time clipping and work order overlays queried from the database.

Usage:
    python scripts/visualize_vehicle_trajectories_wo.py \
        -j "/path/to/vehicle_stats_history.json" \
        -v <vehicle_id> \
        [-t HH:MM-HH:MM] \
        [-b <business_uuid>] [-r <route_uuid>] [-d YYYY-MM-DD] \
        [-o trajectory_map.png]

Arguments:
    -j  Path to vehicle stats history JSON file
    -v  Vehicle ID to select from the JSON (matches 'id' field)
    -t  UTC time range to clip trajectory, e.g. "13:00-14:00"
    -b  Business UUID (required for WO overlay)
    -r  Route UUID (required for WO overlay)
    -d  Service date in ISO format YYYY-MM-DD (required for WO overlay)

Requires DB_RO_CONNECTION_STRING env var when using -b/-r/-d.
"""

import argparse
import json
import math
import os
import re
import random
import struct
import sys
from datetime import datetime, time, timezone
from pathlib import Path

import geopandas as gpd
import matplotlib
import matplotlib.pyplot as plt
import contextily as ctx
import numpy as np

EARTH_CIRCUMFERENCE_METERS = 40075017  # Web Mercator at equator
LABEL_INTERVAL_MINUTES = 2


def load_vehicles(json_path: str) -> list[dict]:
    with open(json_path) as f:
        payload = json.load(f)
    return payload.get("data", [])


def parse_time_range(time_range_str: str) -> tuple[time, time]:
    """Parse 'HH:MM-HH:MM' into a pair of time objects (UTC)."""
    m = re.fullmatch(r"(\d{2}:\d{2})-(\d{2}:\d{2})", time_range_str.strip())
    if not m:
        raise ValueError(
            f"Invalid time range format '{time_range_str}', expected HH:MM-HH:MM"
        )
    start = time.fromisoformat(m.group(1))
    end = time.fromisoformat(m.group(2))
    return start, end


def vehicle_to_gdf(vehicle: dict, time_range: tuple[time, time] | None = None):
    """Convert a vehicle's gps list to a Web Mercator GeoDataFrame, sorted by time.

    If time_range is provided, only points within [start, end) UTC are included.
    """
    gps_points = vehicle.get("gps", [])
    if not gps_points:
        return None, []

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

        if time_range is not None:
            t_start, t_end = time_range
            pt_time = ts.astimezone(timezone.utc).time()
            if not (t_start <= pt_time <= t_end):
                continue

        rows.append({"lat": lat, "lon": lon, "timestamp": ts})

    if not rows:
        return None, []

    rows.sort(key=lambda r: r["timestamp"])

    gdf = gpd.GeoDataFrame(
        rows,
        geometry=gpd.points_from_xy([r["lon"] for r in rows], [r["lat"] for r in rows]),
        crs="EPSG:4326",
    ).to_crs("EPSG:3857")

    return gdf, rows


# ── DB / Work Order helpers ────────────────────────────────────────────────────


def _get_ro_engine():
    """Create a read-only DB engine from DB_RO_CONNECTION_STRING."""
    from sqlalchemy import create_engine

    conn_str = os.getenv("DB_RO_CONNECTION_STRING")
    if not conn_str:
        print("Error: DB_RO_CONNECTION_STRING env var is not set.", file=sys.stderr)
        sys.exit(1)
    return create_engine(conn_str)


def fetch_work_orders(business_id: str, route_id: str, service_date: str) -> list[dict]:
    """Query work orders for a route/date and return list of {rowid, lon, lat}."""
    from sqlalchemy import text

    engine = _get_ro_engine()
    with engine.connect() as conn:
        conn.execute(
            text(
                f"select set_config('app.current_business_id', '{business_id}', false)"
            )
        )
        result = conn.execute(
            text(
                """
                select wo.rowid, addr.geo_location
                from hh_core.hh_work_order as wo
                join hh_core.route_daily_sequence as rds
                    on wo.rowid = rds.work_order_id
                join hh_core.hh_location as loc
                    on wo.location_id = loc.rowid
                join hh_core.hh_address as addr
                    on loc.address_id = addr.rowid
                where rds.route_id = :route_id
                    AND rds.service_date = :service_date
                order by rds."sequence"
                """
            ),
            {"route_id": route_id, "service_date": service_date},
        )
        rows = result.fetchall()

    work_orders = []
    for row in rows:
        wo_id = str(row[0])
        geo_str = row[1]
        try:
            # EWKB hex: 1 byte order + 4 geom type + 4 SRID + 8 lon + 8 lat
            ewkb = bytes.fromhex(geo_str)
            lon, lat = struct.unpack("<dd", ewkb[9:25])
        except Exception:
            # Fallback: WKT "SRID=4326;POINT(-71.79227 42.68092)"
            m = re.search(r"POINT\(([^ ]+)\s+([^ )]+)\)", geo_str)
            if not m:
                print(
                    f"  Warning: could not parse geo_location for WO {wo_id}: {geo_str}",
                    file=sys.stderr,
                )
                continue
            lon = float(m.group(1))
            lat = float(m.group(2))
        work_orders.append({"rowid": wo_id, "lon": lon, "lat": lat})

    return work_orders


def work_orders_to_gdf(work_orders: list[dict]) -> gpd.GeoDataFrame | None:
    """Convert work order list to a Web Mercator GeoDataFrame."""
    if not work_orders:
        return None
    gdf = gpd.GeoDataFrame(
        work_orders,
        geometry=gpd.points_from_xy(
            [w["lon"] for w in work_orders],
            [w["lat"] for w in work_orders],
        ),
        crs="EPSG:4326",
    ).to_crs("EPSG:3857")
    return gdf


def draw_work_orders(ax, wo_gdf: gpd.GeoDataFrame, work_orders: list[dict]):
    """Overlay work order locations as large purple circles with ID labels."""
    purple = "#7B2FBE"
    for i, (geom, wo) in enumerate(zip(wo_gdf.geometry, work_orders)):
        ax.plot(
            geom.x,
            geom.y,
            "o",
            color=purple,
            markersize=14,
            markeredgewidth=1.5,
            markeredgecolor="white",
            zorder=6,
            label="Work Orders" if i == 0 else "_nolegend_",
        )
        label = wo["rowid"][:8]
        ax.annotate(
            label,
            xy=(geom.x, geom.y),
            xytext=(0, -18),
            textcoords="offset points",
            fontsize=6,
            fontweight="bold",
            color=purple,
            ha="center",
            va="top",
            zorder=7,
        )


# ── Shared plotting helpers ────────────────────────────────────────────────────


def auto_zoom(gdf_all: gpd.GeoDataFrame) -> int:
    bounds = gdf_all.total_bounds
    x_min, y_min, x_max, y_max = bounds
    max_extent = max(x_max - x_min, y_max - y_min)
    if max_extent <= 0:
        return 15
    zoom = math.log2(EARTH_CIRCUMFERENCE_METERS / max_extent)
    zoom = max(0, min(19, int(zoom) + 4))
    return zoom


def draw_time_labels(ax, gdf: gpd.GeoDataFrame, rows: list[dict], color):
    interval_seconds = LABEL_INTERVAL_MINUTES * 60
    last_ts = None
    xs = gdf.geometry.x.tolist()
    ys = gdf.geometry.y.tolist()
    for row, x, y in zip(rows, xs, ys):
        ts = row["timestamp"].timestamp()
        if last_ts is None or (ts - last_ts) >= interval_seconds:
            ax.annotate(
                row["timestamp"].astimezone(timezone.utc).strftime("%H:%M:%S"),
                xy=(x, y),
                xytext=(random.uniform(-50, 50), random.uniform(-50, 50)),
                textcoords="offset points",
                fontsize=5,
                color=color,
                bbox=dict(
                    boxstyle="round,pad=0.2",
                    facecolor="white",
                    edgecolor=color,
                    alpha=0.75,
                    linewidth=0.7,
                ),
                arrowprops=dict(arrowstyle="-", color=color, lw=0.5),
                zorder=4,
            )
            last_ts = ts


def main():
    parser = argparse.ArgumentParser(
        description="Plot a single vehicle's GPS trajectory with optional WO overlay."
    )
    parser.add_argument(
        "-j",
        "--json",
        dest="json_file",
        required=True,
        help="Path to vehicle stats history JSON",
    )
    parser.add_argument(
        "-v", "--vehicle-id", required=True, help="Vehicle ID to select from JSON"
    )
    parser.add_argument(
        "-t",
        "--time-range",
        help="UTC time range to clip trajectory, format HH:MM-HH:MM",
    )
    parser.add_argument(
        "-b", "--business-id", help="Business UUID (required for WO overlay)"
    )
    parser.add_argument("-r", "--route-id", help="Route UUID (required for WO overlay)")
    parser.add_argument(
        "-d",
        "--date",
        dest="service_date",
        help="Service date YYYY-MM-DD (required for WO overlay)",
    )
    parser.add_argument(
        "-o", "--output", default=None, help="Save plot to this PNG path"
    )
    args = parser.parse_args()

    # Validate WO args
    wo_args = [args.business_id, args.route_id, args.service_date]
    if any(wo_args) and not all(wo_args):
        parser.error("All of -b, -r, and -d are required together for WO overlay.")

    matplotlib.use("MacOSX")

    random.seed(42)

    # Parse time range
    time_range = None
    if args.time_range:
        try:
            time_range = parse_time_range(args.time_range)
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)

    # Load and filter vehicle
    vehicles = load_vehicles(args.json_file)
    vehicle = next(
        (v for v in vehicles if str(v.get("id", "")) == args.vehicle_id),
        None,
    )
    if vehicle is None:
        available = [v.get("id", "?") for v in vehicles]
        print(
            f"Error: vehicle ID '{args.vehicle_id}' not found in JSON.\n"
            f"Available IDs: {available}",
            file=sys.stderr,
        )
        sys.exit(1)

    gdf, rows = vehicle_to_gdf(vehicle, time_range=time_range)
    if gdf is None or gdf.empty:
        print("No GPS data for the selected vehicle / time range.", file=sys.stderr)
        sys.exit(1)

    name = vehicle.get("name", vehicle.get("id", "Unknown"))
    print(f"Plotting {name}: {len(rows)} points")

    fig, ax = plt.subplots(figsize=(16, 11))
    color = "#1f77b4"  # consistent single-vehicle blue

    ax.plot(
        gdf.geometry.x,
        gdf.geometry.y,
        ".-",
        color=color,
        linewidth=1.2,
        markersize=4,
        alpha=0.85,
        label=name,
        zorder=3,
    )
    # Start marker
    ax.plot(
        gdf.geometry.x.iloc[0],
        gdf.geometry.y.iloc[0],
        "o",
        color=color,
        markersize=9,
        markeredgewidth=1.2,
        markeredgecolor="white",
        zorder=5,
    )
    # End marker
    ax.plot(
        gdf.geometry.x.iloc[-1],
        gdf.geometry.y.iloc[-1],
        "s",
        color=color,
        markersize=9,
        markeredgewidth=1.2,
        markeredgecolor="white",
        zorder=5,
    )
    draw_time_labels(ax, gdf, rows, color)

    # Work order overlay
    all_gdfs = [gdf]
    if all(wo_args):
        print(f"Fetching work orders for route {args.route_id} on {args.service_date}…")
        work_orders = fetch_work_orders(
            args.business_id, args.route_id, args.service_date
        )
        if not work_orders:
            print("  No work orders returned.", file=sys.stderr)
        else:
            print(f"  Overlaying {len(work_orders)} work order(s).")
            wo_gdf = work_orders_to_gdf(work_orders)
            if wo_gdf is not None:
                draw_work_orders(ax, wo_gdf, work_orders)
                all_gdfs.append(wo_gdf)

    combined = gpd.GeoDataFrame(
        pd.concat(all_gdfs, ignore_index=True) if len(all_gdfs) > 1 else all_gdfs[0],
        crs="EPSG:3857",
    )

    zoom = auto_zoom(combined)
    print(f"Using zoom level {zoom}")
    try:
        ctx.add_basemap(
            ax,
            source=ctx.providers.OpenStreetMap.Mapnik,
            zoom=zoom,
            attribution_size=6,
            alpha=1.0,
        )
    except Exception as e:
        print(f"Warning: could not add basemap: {e}", file=sys.stderr)

    ax.set_xlabel("Easting (m)")
    ax.set_ylabel("Northing (m)")
    ax.set_aspect("equal")

    stem = Path(args.json_file).stem
    time_suffix = f"  |  {args.time_range} UTC" if args.time_range else ""
    fig.suptitle(f"{stem}  —  {name}{time_suffix}", fontsize=13, fontweight="bold")
    ax.set_title(
        "Circle = start, Square = end  |  Labels every 2 min  |  Purple circles = Work Orders",
        fontsize=9,
        color="gray",
    )

    ax.legend(
        loc="upper right",
        fontsize=8,
        labelspacing=0.8,
        handlelength=2,
        borderpad=0.8,
        framealpha=0.85,
    )
    plt.tight_layout()

    if args.output:
        plt.savefig(args.output, dpi=150, bbox_inches="tight")
        print(f"Saved to {args.output}")

    plt.show()
    plt.close(fig)


# pandas import deferred so it's only needed at runtime (mirrors geo_utils pattern)
import pandas as pd

if __name__ == "__main__":
    main()
