#!/usr/bin/env python3
"""Visualize a driver's GPS trajectory from the hh_core.driver_location table."""

import argparse
import sys
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text

from src.db import SessionTrajectory, get_driver_locations
from src.geo_utils import (
    convert_locations_to_dataframe,
    parse_geo_location_ewkb,
    visualize_trajectory,
)
from src.trajectory_stop_detection import (
    detect_stops_dbscan,
    filter_short_stops,
    generate_stop_summary,
    merge_nearby_stops,
)
from src.pubsub import DBSCAN_EPS_METERS, DBSCAN_MIN_SAMPLES


def _parse_time_range(value: str) -> tuple[str, str]:
    """Parse a time-range string like '13:24:50 - 13:50:00' into (start, end) time strings."""
    segments = value.split(" - ")
    if len(segments) != 2:
        raise ValueError(
            f"Cannot parse time range '{value}'. Expected format: 'HH:MM:SS - HH:MM:SS'"
        )
    return segments[0].strip(), segments[1].strip()


def _build_utc_datetime(date_str: str, time_str: str) -> datetime:
    """Combine an ISO date string (YYYY-MM-DD) and a time string (HH:MM:SS) into a UTC datetime."""
    return datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M:%S").replace(
        tzinfo=timezone.utc
    )


def get_work_orders(
    business_id: uuid.UUID,
    route_id: uuid.UUID,
    service_date: str,
    min_timestamp: datetime,
    max_timestamp: datetime,
) -> list[dict[str, Any]]:
    """Return work orders for the given route/date within the time range, ordered by sequence then serviced_at."""
    if not SessionTrajectory:
        print("RO database not configured (DB_RO_CONNECTION_STRING missing).")
        return []

    db = SessionTrajectory()
    try:
        db.execute(
            text(
                f"select set_config('app.current_business_id', '{str(business_id)}', false)"
            )
        )
        db.execute(text("SET LOCAL statement_timeout = '2min'"))
        rows = db.execute(
            text(
                """
                SELECT rds.work_order_id,
                       wo.work_order_status,
                       rds."sequence",
                       wo.serviced_at,
                       wo.event_latitude,
                       wo.event_longitude,
                       addr.geo_location
                FROM hh_core.route_daily_sequence AS rds
                JOIN hh_core.hh_work_order AS wo
                  ON rds.work_order_id = wo.rowid
                JOIN hh_core.hh_location AS loc
                  ON wo.location_id = loc.rowid
                JOIN hh_core.hh_address AS addr
                  ON loc.address_id = addr.rowid
                WHERE rds.route_id     = :route_id
                  AND rds.service_date = :service_date
                  AND wo.serviced_at IS NOT NULL
                  AND wo.serviced_at >= :min_timestamp
                  AND wo.serviced_at <= :max_timestamp
                ORDER BY rds."sequence", wo.serviced_at
                """
            ),
            {
                "route_id": str(route_id),
                "service_date": service_date,
                "min_timestamp": min_timestamp,
                "max_timestamp": max_timestamp,
            },
        ).fetchall()

        return [
            {
                "work_order_id": str(row[0]),
                "work_order_status": row[1],
                "sequence": row[2],
                "serviced_at": row[3],
                "event_latitude": row[4],
                "event_longitude": row[5],
                "geo_location": row[6],
            }
            for row in rows
        ]
    except Exception as exc:
        print(f"Error querying work orders: {exc}")
        return []
    finally:
        db.close()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Query driver_location and visualize the GPS trajectory for a given route/time window."
    )
    parser.add_argument("-b", "--business-id", required=True, help="Business UUID")
    parser.add_argument("-r", "--route-id", required=True, help="Route UUID")
    parser.add_argument(
        "-d",
        "--date",
        required=True,
        help="Service date in ISO format (YYYY-MM-DD)",
    )
    parser.add_argument(
        "-t",
        "--time-range",
        required=True,
        help='UTC time range as a single string, e.g. "13:24:50 - 13:50:00"',
    )
    parser.add_argument(
        "-s",
        "--save",
        action="store_true",
        help="Save the trajectory plot to a PNG file",
    )
    args = parser.parse_args()

    # Validate and parse business_id / route_id
    try:
        business_id = uuid.UUID(args.business_id)
    except ValueError:
        print(f"Invalid business_id '{args.business_id}': not a valid UUID.")
        return 1

    try:
        route_id = uuid.UUID(args.route_id)
    except ValueError:
        print(f"Invalid route_id '{args.route_id}': not a valid UUID.")
        return 1

    # Validate date
    try:
        datetime.strptime(args.date, "%Y-%m-%d")
    except ValueError:
        print(f"Invalid date '{args.date}'. Expected ISO format YYYY-MM-DD.")
        return 1

    # Parse time range
    try:
        start_time_str, end_time_str = _parse_time_range(args.time_range)
        min_timestamp = _build_utc_datetime(args.date, start_time_str)
        max_timestamp = _build_utc_datetime(args.date, end_time_str)
    except ValueError as exc:
        print(f"Invalid time range: {exc}")
        return 1

    if min_timestamp >= max_timestamp:
        print(
            f"Start time '{start_time_str}' must be before end time '{end_time_str}'."
        )
        return 1

    print(f"Querying driver locations...")

    locations = get_driver_locations(
        business_id=business_id,
        route_id=route_id,
        service_date=args.date,
        min_timestamp=min_timestamp,
        max_timestamp=max_timestamp,
    )

    if not locations:
        print("No driver locations found for the given parameters.")
        return 1

    print(f"Found {len(locations)} location points.")

    df = convert_locations_to_dataframe(locations)

    if df.empty:
        print("Could not parse any valid GPS coordinates from the query results.")
        return 1

    # Detect stops in the trajectory
    print(f"\nDetecting stops...")
    df_clustered = detect_stops_dbscan(
        df, eps_meters=DBSCAN_EPS_METERS, min_samples=DBSCAN_MIN_SAMPLES
    )
    df_filtered = filter_short_stops(df_clustered)
    df_merged = merge_nearby_stops(df_filtered)
    stop_summary = generate_stop_summary(df_merged)

    stop_markers = []
    if stop_summary is not None and not stop_summary.empty:
        for _, stop in stop_summary.iterrows():
            stop_markers.append(
                {
                    "lat": float(stop["avg_lat"]),
                    "lon": float(stop["avg_lon"]),
                    "start_time": float(stop["start_time"]),
                    "duration_seconds": float(stop["duration_seconds"]),
                    "stop_id": int(stop["stop_id"]),
                }
            )
        print(f"Found {len(stop_markers)} stop(s).")
    else:
        print("No stops detected.")

    # Look up work orders for this route/date before plotting so they can be overlaid
    print(f"\nQuerying work orders...")
    work_orders = get_work_orders(
        business_id=business_id,
        route_id=route_id,
        service_date=args.date,
        min_timestamp=min_timestamp,
        max_timestamp=max_timestamp,
    )

    _status_color = {
        "serviced": "green",
        "skipped": "orange",
        "hold": "blue",
    }

    address_markers = []
    for wo in work_orders:
        geo_location = wo.get("geo_location")
        if geo_location:
            addr_lat, addr_lon = parse_geo_location_ewkb(geo_location)
            if addr_lat is not None and addr_lon is not None:
                address_markers.append({"lat": addr_lat, "lon": addr_lon})

    extra_markers = []
    for wo in work_orders:
        status = (wo["work_order_status"] or "").lower()
        color = _status_color.get(status, "gray")
        label = wo["work_order_status"] or "Unknown"
        serviced_at = wo["serviced_at"]
        serviced_at_iso = (
            serviced_at.strftime("%H:%M:%S")
            if hasattr(serviced_at, "strftime")
            else str(serviced_at)[11:19]
        )
        if wo["event_latitude"] is not None and wo["event_longitude"] is not None:
            extra_markers.append(
                {
                    "lat": float(wo["event_latitude"]),
                    "lon": float(wo["event_longitude"]),
                    "color": color,
                    "label": label,
                    "annotation": f"{wo['work_order_id']}\n{serviced_at_iso}",
                }
            )

    if not work_orders:
        print("No work orders found.")
    else:
        print(f"Found {len(work_orders)} work order(s):\n")
        header = f"{'Seq':>4}  {'Status':<20}  {'Serviced At':<26}  {'Lat':>10}  {'Lon':>11}  Work Order ID"
        print(header)
        print("-" * len(header))
        for wo in work_orders:
            serviced_at = (
                str(wo["serviced_at"]) if wo["serviced_at"] is not None else ""
            )
            lat = (
                f"{wo['event_latitude']:.6f}"
                if wo["event_latitude"] is not None
                else "N/A"
            )
            lon = (
                f"{wo['event_longitude']:.6f}"
                if wo["event_longitude"] is not None
                else "N/A"
            )
            print(
                f"{wo['sequence']:>4}  {wo['work_order_status']:<20}  {serviced_at:<26}  "
                f"{lat:>10}  {lon:>11}  {wo['work_order_id']}"
            )

    if stop_summary is not None and not stop_summary.empty:
        print(f"\nDetected stops:\n")
        stop_header = f"{'Stop':>4}  {'Start Time':>12}  {'End Time':>12}  {'Avg Lat':>10}  {'Avg Lon':>11}  {'Duration(s)':>11}  {'Points':>6}"
        print(stop_header)
        print("-" * len(stop_header))
        for _, stop in stop_summary.iterrows():
            print(
                f"{int(stop['stop_id']):>4}  {stop['start_time']:>12.1f}  {stop['end_time']:>12.1f}  "
                f"{stop['avg_lat']:>10.6f}  {stop['avg_lon']:>11.6f}  {stop['duration_seconds']:>11.1f}  {int(stop['n_points']):>6}"
            )

    output_id = f"{route_id}_{args.date}_{start_time_str.replace(':', '')}_{end_time_str.replace(':', '')}"
    output_path = visualize_trajectory(
        df=df,
        work_order_id=output_id,
        work_order_location=(None, None),
        stop_markers=stop_markers or None,
        clustered_df=df_merged,
        extra_markers=extra_markers or None,
        address_markers=address_markers or None,
        show_plot=True,
        save_plot=args.save,
        title=f"Route {route_id} on {args.date}",
        subtitle=args.time_range,
    )

    if output_path:
        print(f"Saved trajectory plot: {output_path}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
