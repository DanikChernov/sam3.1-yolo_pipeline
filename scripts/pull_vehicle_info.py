#!/usr/bin/env python3
"""
Pull vehicle info from Samsara API and write it to a CSV file.

Usage:
    python pull_vehicle_info.py <SAMSARA_API_KEY>
"""

import argparse
import csv
import sys

import requests

SAMSARA_VEHICLES_URL = "https://api.samsara.com/fleet/vehicles"
OUTPUT_FILE = "vehicles.csv"
CSV_FIELDS = ["id", "name", "make", "model", "year", "licensePlate"]


def fetch_vehicles(api_key: str) -> list[dict]:
    """Fetch all vehicles from the Samsara API, handling pagination."""
    headers = {"Authorization": f"Bearer {api_key}"}
    vehicles = []
    url = SAMSARA_VEHICLES_URL

    while True:
        response = requests.get(url, headers=headers)
        response.raise_for_status()
        payload = response.json()

        vehicles.extend(payload.get("data", []))

        # Handle pagination via cursor
        pagination = payload.get("pagination", {})
        if pagination.get("hasNextPage") and pagination.get("endCursor"):
            url = f"{SAMSARA_VEHICLES_URL}?after={pagination['endCursor']}"
        else:
            break

    return vehicles


def write_csv(vehicles: list[dict], output_path: str) -> None:
    """Extract selected fields and write them to a CSV file."""
    with open(output_path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for vehicle in vehicles:
            row = {field: vehicle.get(field, "") for field in CSV_FIELDS}
            writer.writerow(row)


def main():
    parser = argparse.ArgumentParser(
        description="Pull vehicle info from the Samsara API and save to CSV."
    )
    parser.add_argument(
        "-k", "--api-key", help="Samsara API key (used as Bearer token)"
    )
    parser.add_argument(
        "-o",
        "--output",
        default=OUTPUT_FILE,
        help=f"Output CSV path (default: {OUTPUT_FILE})",
    )
    args = parser.parse_args()

    if not args.api_key:
        parser.error("Samsara API key is required")
        sys.exit(1)

    print(f"Fetching vehicles from {SAMSARA_VEHICLES_URL} ...")
    try:
        vehicles = fetch_vehicles(args.api_key)
    except requests.HTTPError as e:
        print(f"API request failed: {e}", file=sys.stderr)
        sys.exit(1)

    print(f"Retrieved {len(vehicles)} vehicle(s). Writing to {args.output} ...")
    write_csv(vehicles, args.output)
    print(f"Done — wrote {args.output}")
    print(",".join(v.get("id", "") for v in vehicles))


if __name__ == "__main__":
    main()
