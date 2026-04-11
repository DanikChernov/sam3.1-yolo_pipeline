#!/usr/bin/env python3
"""
Test script to publish a WorkOrderEvent message to the Pub/Sub topic.

This script authenticates to GCP using Application Default Credentials (ADC),
the same method used by src/gcs.py and src/pubsub.py.

Usage:
    python -m test.publish_test_message  # Use manual/hardcoded values
    python -m test.publish_test_message --rowid <uuid>  # Query DB for work order data
    python -m test.publish_test_message --route-id <uuid> --service-date <YYYY-MM-DD>

Environment Variables:
    GOOGLE_CLOUD_PROJECT: GCP project ID (default: hh-product)
    TOPIC_ID: Pub/Sub topic ID (default: dev1-wo-status-events)
    DB_RO_CONNECTION_STRING: Database connection string (RO, required for --rowid)
    GOOGLE_APPLICATION_CREDENTIALS: Path to service account key file (optional, for local dev)
"""

import os
import json
import time
import uuid
import logging
import argparse
from datetime import date, datetime, timezone
from typing import Optional, Dict, Any, List

from google.cloud import pubsub_v1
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
from tqdm import tqdm

# Configure logging
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

# --- Configuration ---
PROJECT_ID = os.getenv("GOOGLE_CLOUD_PROJECT", "hh-product")
TOPIC_PATH = os.getenv("TOPIC_WO_STATUS_EVENTS")
DB_RO_CONNECTION_STRING = os.getenv("DB_RO_CONNECTION_STRING")

# --- Batch Mode Settings ---
BATCH_SLEEP_SECONDS = 1  # Seconds to sleep between messages in batch mode

# Fully manual message values
BUSINESS_ID = "cb9842ed-e9ce-4fe1-acb8-a08f349cbdb2"
ROUTE_ID = "f17244f9-49ec-48d7-9057-40071adfef8b"
ACCOUNT_ID = "cb9842ed-e9ce-4fe1-acb8-a08f349cbdb2"
WORK_ORDER_ID = "14533995-560d-40fe-8d4e-357af5dd58cb"
WORK_ORDER_LAT = 42.6853534
WORK_ORDER_LON = -71.8934967
SERVICE_DATE = "2026-01-07"
TIMESTAMP = "2026-01-07T14:19:00"


if TOPIC_PATH is None:
    logger.error(
        "TOPIC_WO_STATUS_EVENTS environment variable is not set. Please set it to the full topic path (e.g. 'projects/hh-product/topics/dev1-wo-status-events') and try again."
    )
    exit(1)


# --- Database Setup ---
Session = None

if DB_RO_CONNECTION_STRING:
    try:
        engine = create_engine(DB_RO_CONNECTION_STRING)
        Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
        logger.debug("Database engine created.")
    except Exception as e:
        logger.error(f"Failed to create database engine: {e}")
else:
    logger.warning(
        "No database connection string configured. DB queries will not be available."
    )

# --- Retry Strategy ---
retry_db = retry(
    stop=stop_after_attempt(5),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    retry=retry_if_exception_type((OperationalError, DisconnectionError)),
    before_sleep=before_sleep_log(logger, logging.WARNING),
)


def create_work_order_event_manual() -> dict:
    """
    Creates a sample WorkOrderEvent message using manual/hardcoded values.
    """
    return {
        "event_type": "work_order.serviced",
        "work_order_id": WORK_ORDER_ID if WORK_ORDER_ID else str(uuid.uuid4()),
        "business_id": BUSINESS_ID if BUSINESS_ID else str(uuid.uuid4()),
        "route_id": ROUTE_ID if ROUTE_ID else str(uuid.uuid4()),
        "account_id": ACCOUNT_ID if ACCOUNT_ID else str(uuid.uuid4()),
        "service_date": SERVICE_DATE if SERVICE_DATE else date.today().isoformat(),
        "location_lat": WORK_ORDER_LAT if WORK_ORDER_LAT else None,
        "location_long": WORK_ORDER_LON if WORK_ORDER_LON else None,
        "container": [
            {
                "container_id": str(uuid.uuid4()),
                "container_location_lat": WORK_ORDER_LAT if WORK_ORDER_LAT else None,
                "container_location_long": WORK_ORDER_LON if WORK_ORDER_LON else None,
            }
        ],
        "file_path": f"videos/{date.today().isoformat()}/test-video-{uuid.uuid4()}.mp4",
        "timestamp": TIMESTAMP if TIMESTAMP else datetime.now(timezone.utc).isoformat(),
        "metadata": {"source": "calibration", "test_run": True},
    }


@retry_db
def lookup_route_id(
    work_order_id: uuid.UUID, business_id: uuid.UUID
) -> Optional[uuid.UUID]:
    """
    Looks up the route_id for a given work_order_id from the route_daily_sequence table.

    Args:
        work_order_id: UUID of the work order to look up.
        business_id: UUID of the business (needed for RLS policy).

    Returns:
        The route_id UUID if found, or None if not found or database not configured.
    """
    if not Session:
        logger.error("Database not configured.")
        return None

    # Validate work_order_id is a non-empty, valid UUID
    if not work_order_id:
        logger.error("work_order_id is empty or None")
        return None

    db = Session()
    try:
        # Set business_id config required by RLS policy on route_daily_sequence
        db.execute(
            text(
                f"SELECT set_config('app.current_business_id', '{str(business_id)}', false)"
            )
        )

        query = text(
            """
            SELECT route_id
            FROM hh_core.route_daily_sequence
            WHERE work_order_id = :work_order_id
            LIMIT 1
        """
        )

        result = db.execute(query, {"work_order_id": str(work_order_id)})
        row = result.fetchone()

        if row:
            route_id = row[0]
            logger.debug(f"Found route_id={route_id} for work_order_id={work_order_id}")
            return route_id
        else:
            logger.warning(
                f"No route_daily_sequence record found for work_order_id: {work_order_id}"
            )
            return None

    except Exception as e:
        logger.error(f"Error looking up route_id: {e}")
        raise  # Re-raise to trigger retry
    finally:
        db.close()


def create_work_order_event_db(
    work_order_id: uuid.UUID,
    business_id: uuid.UUID,
    account_id: uuid.UUID,
    event_latitude: float,
    event_longitude: float,
    serviced_at: datetime,
    route_id: Optional[uuid.UUID] = None,
) -> dict:
    """
    Creates a WorkOrderEvent message using data from the database.

    Args:
        work_order_id: Work order UUID from database
        business_id: Business UUID from database
        account_id: Account UUID from database
        event_latitude: Latitude from database (can be None)
        event_longitude: Longitude from database (can be None)
        serviced_at: Timestamp from database (can be None or datetime)
    """

    if not route_id:
        logger.debug(f"Looking up route_id for work_order_id: {work_order_id}")
        route_id = lookup_route_id(work_order_id, business_id)
        if not route_id:
            logger.error(
                f"Failed to lookup route_id for work_order_id: {work_order_id}"
            )
            return None

    service_date = serviced_at.date().isoformat()
    file_path = f"videos/{business_id}/{service_date}/{work_order_id}/video.mp4"

    return {
        "event_type": "work_order.serviced",
        "work_order_id": str(work_order_id),
        "business_id": str(business_id),
        "route_id": str(route_id),
        "account_id": str(account_id),
        "service_date": serviced_at.date().isoformat(),
        "location_lat": float(event_latitude) if event_latitude is not None else None,
        "location_long": (
            float(event_longitude) if event_longitude is not None else None
        ),
        "container": [
            {
                "container_id": str(uuid.uuid4()),
                "container_location_lat": (
                    float(event_latitude) if event_latitude is not None else None
                ),
                "container_location_long": (
                    float(event_longitude) if event_longitude is not None else None
                ),
            }
        ],
        "file_path": file_path,
        "timestamp": serviced_at.isoformat(),
        "metadata": {"source": "test_publisher_cli", "from_db": True},
    }


@retry_db
def get_work_order_data_by_rowid(
    rowid: uuid.UUID, business_id: uuid.UUID
) -> Optional[Dict[str, Any]]:
    """
    Queries the hh_work_order table for event_longitude, event_latitude, serviced_at,
    business_id, and account_id fields given a rowid UUID.

    Args:
        rowid: UUID of the work order row to query
        business_id: UUID of the business (used for database config)

    Returns:
        Dictionary with 'work_order_id', 'event_longitude', 'event_latitude', 'serviced_at',
        'business_id', and 'account_id' keys, or None if not found or database not configured.
    """
    if not Session:
        logger.error("Database not configured.")
        return None

    db = Session()

    # first set the business_id config
    try:
        db.execute(
            text(
                f"select set_config('app.current_business_id', '{str(business_id)}', false)"
            )
        )
    except Exception as e:
        logger.error(f"Error setting business_id config: {e}")
    logger.debug(f"Business ID config set to: {business_id}")

    try:
        # Query for all required fields from hh_work_order table by rowid
        query = text(
            """
            SELECT rowid, event_longitude, event_latitude, serviced_at, business_id, account_id
            FROM hh_core.hh_work_order
            WHERE rowid = :rowid
        """
        )

        result = db.execute(query, {"rowid": str(rowid)})
        row = result.fetchone()

        if row:
            return {
                "work_order_id": row[0],
                "event_longitude": float(row[1]) if row[1] is not None else None,
                "event_latitude": float(row[2]) if row[2] is not None else None,
                "serviced_at": row[3] if row[3] is not None else None,
                "business_id": row[4] if row[4] is not None else None,
                "account_id": row[5] if row[5] is not None else None,
            }
        else:
            logger.warning(f"No record found for rowid: {rowid}")
            return None

    except Exception as e:
        logger.error(f"Error querying work order data: {e}")
        raise  # Re-raise to trigger retry
    finally:
        db.close()


@retry_db
def get_work_orders_by_route(
    route_id: uuid.UUID,
    service_date: str,
    business_id: uuid.UUID,
) -> Optional[List[Dict[str, Any]]]:
    """
    Queries for all work orders on a given route and service date, returning
    full work order data needed to publish events.

    Args:
        route_id: UUID of the route
        service_date: ISO date string (e.g. '2026-02-02')
        business_id: UUID of the business (used for RLS config)

    Returns:
        List of dicts with work order data, or None if DB not configured or no results.
    """
    if not Session:
        logger.error("Database not configured.")
        return None

    db = Session()
    try:
        db.execute(
            text(
                f"SELECT set_config('app.current_business_id', '{str(business_id)}', false)"
            )
        )

        query = text(
            """
            SELECT rds.work_order_id, wo.event_longitude, wo.event_latitude,
                   wo.serviced_at, wo.account_id
            FROM hh_core.route_daily_sequence AS rds
            JOIN hh_core.hh_work_order AS wo
              ON rds.work_order_id = wo.rowid
            WHERE rds.route_id = :route_id
              AND rds.service_date = :service_date
            ORDER BY rds."sequence"
        """
        )

        result = db.execute(
            query,
            {
                "route_id": str(route_id),
                "service_date": service_date,
            },
        )
        rows = result.fetchall()

        if not rows:
            logger.warning(
                f"No work orders found for route_id={route_id}, service_date={service_date}"
            )
            return None

        work_orders = []
        for row in rows:
            if row[1] is None or row[2] is None or row[3] is None:
                logger.debug(
                    f"Skipping work_order_id={row[0]} due to missing required fields "
                    f"(event_longitude, event_latitude, or serviced_at)."
                )
                continue
            work_orders.append(
                {
                    "work_order_id": row[0],
                    "event_longitude": float(row[1]),
                    "event_latitude": float(row[2]),
                    "serviced_at": row[3],
                    "business_id": business_id,
                    "account_id": row[4] if row[4] is not None else None,
                }
            )

        if len(work_orders) == 0:
            logger.warning(
                f"No valid work orders found for route_id={route_id}, service_date={service_date} after filtering for required fields."
            )
            return None

        logger.info(
            f"Found {len(work_orders)} work order(s) for route_id={route_id}, service_date={service_date}"
        )
        return work_orders

    except Exception as e:
        logger.error(f"Error querying work orders by route: {e}")
        raise  # Re-raise to trigger retry
    finally:
        db.close()


def publish_message(message_data: dict) -> str:
    """
    Publishes a message to the configured Pub/Sub topic.

    Uses Application Default Credentials (ADC) for authentication,
    the same method used by src/gcs.py.

    Returns:
        The published message ID.
    """
    publisher = pubsub_v1.PublisherClient()

    # Encode message data as JSON bytes
    data = json.dumps(message_data).encode("utf-8")

    logger.debug(f"Publishing message to {TOPIC_PATH}...")
    logger.debug(f"Message payload: {json.dumps(message_data, indent=2)}")

    # Publish the message
    future = publisher.publish(TOPIC_PATH, data)
    message_id = future.result()

    logger.debug(f"Published message with ID: {message_id}")
    return message_id


def check_topic_access() -> bool:
    """
    Checks if the Pub/Sub topic is accessible.
    """
    try:
        publisher = pubsub_v1.PublisherClient()
        publisher.get_topic(request={"topic": TOPIC_PATH})
        logger.info(f"Topic {TOPIC_PATH} is accessible.")
        return True
    except Exception as e:
        logger.error(f"Failed to access topic: {e}")
        return False


def publish_single_work_order(
    business_id: uuid.UUID, work_order_id: uuid.UUID, count: int = 1
) -> str:
    # Query database if work_order_id is provided
    db_data = None
    if work_order_id:
        if not business_id:
            logger.error(
                "--business-id is required when using --work-order-id to query database."
            )
            return 1

        try:
            rowid_uuid = uuid.UUID(work_order_id)
            business_id_uuid = uuid.UUID(business_id)
            logger.debug(
                f"Querying database for rowid: {rowid_uuid} with business_id: {business_id_uuid}"
            )
            db_data = get_work_order_data_by_rowid(rowid_uuid, business_id_uuid)
            if db_data:
                logger.debug(
                    f"Retrieved from DB: work_order_id={db_data.get('work_order_id')}, "
                    f"longitude={db_data.get('event_longitude')}, "
                    f"latitude={db_data.get('event_latitude')}, "
                    f"serviced_at={db_data.get('serviced_at')}, "
                    f"business_id={db_data.get('business_id')}, "
                    f"account_id={db_data.get('account_id')}"
                )
            else:
                logger.error(f"No data found for rowid: {rowid_uuid}.")
                return 1
        except ValueError as e:
            logger.error(f"Invalid UUID format for work_order_id or business_id: {e}")
            return 1
        except Exception as e:
            logger.error(f"Error querying database: {e}")
            return 1

    # Publish messages
    for i in range(count):
        if db_data:
            # Validate required fields are present
            if (
                not db_data.get("work_order_id")
                or not db_data.get("business_id")
                or not db_data.get("account_id")
                or not db_data.get("event_latitude")
                or not db_data.get("event_longitude")
                or not db_data.get("serviced_at")
            ):
                logger.error(
                    "Missing required fields from database (work_order_id, business_id, account_id, "
                    "event_latitude, event_longitude, or serviced_at). "
                )
                return 1
            else:
                # Use database values to create work order event
                message = create_work_order_event_db(
                    work_order_id=db_data.get("work_order_id"),
                    business_id=db_data.get("business_id"),
                    account_id=db_data.get("account_id"),
                    event_latitude=db_data.get("event_latitude"),
                    event_longitude=db_data.get("event_longitude"),
                    serviced_at=db_data.get("serviced_at"),
                )
        else:
            # Use manual values
            message = create_work_order_event_manual()

        # Override work_order_id if provided via command line
        if work_order_id:
            message["work_order_id"] = str(work_order_id)

        if count > 1:
            logger.info(f"Publishing message {i + 1} of {count}")

        publish_message(message)
        logger.debug(f"Message content: work_order_id={message['work_order_id']}")

    logger.info(f"Successfully published {count} message(s).")


def publish_route_batch(route_id: str, service_date: str, business_id: str) -> int:
    """
    Publishes work order events for all work orders on a given route and service date.

    Args:
        route_id: Route UUID string.
        service_date: ISO date string (e.g. '2026-02-02').
        business_id: Business UUID string.

    Returns:
        0 on success, 1 on failure.
    """
    if not business_id:
        logger.error("--business-id is required for batch mode.")
        return 1

    try:
        route_id_uuid = uuid.UUID(route_id)
        business_id_uuid = uuid.UUID(business_id)
        # Validate date format
        date.fromisoformat(service_date)
    except ValueError as e:
        logger.error(f"Invalid argument format: {e}")
        return 1

    logger.debug(
        f"Batch mode: route_id={route_id_uuid}, service_date={service_date}, business_id={business_id_uuid}"
    )

    try:
        work_orders = get_work_orders_by_route(
            route_id_uuid, service_date, business_id_uuid
        )
    except Exception as e:
        logger.error(f"Error querying work orders: {e}")
        return 1

    if not work_orders:
        return 1

    # --- Publish each work order ---
    published = 0
    skipped = 0
    for idx, wo_data in enumerate(tqdm(work_orders), 1):
        # Validate required fields
        if (
            not wo_data.get("work_order_id")
            or not wo_data.get("business_id")
            or not wo_data.get("account_id")
            or not wo_data.get("serviced_at")
            or not wo_data.get("event_latitude")
            or not wo_data.get("event_longitude")
        ):
            logger.debug(
                f"[{idx}/{len(work_orders)}] Skipping work_order_id={wo_data.get('work_order_id')} "
                f"— missing required fields."
            )
            skipped += 1
            continue

        message = create_work_order_event_db(
            work_order_id=wo_data["work_order_id"],
            business_id=wo_data["business_id"],
            account_id=wo_data["account_id"],
            event_latitude=wo_data.get("event_latitude"),
            event_longitude=wo_data.get("event_longitude"),
            serviced_at=wo_data["serviced_at"],
            route_id=route_id_uuid,
        )

        if not message:
            logger.debug(
                f"[{idx}/{len(work_orders)}] Skipping work_order_id={wo_data['work_order_id']} "
                f"— failed to create message."
            )
            skipped += 1
            continue

        logger.debug(
            f"[{idx}/{len(work_orders)}] Published w/o {message['work_order_id']} @ {message['timestamp']}"
        )

        publish_message(message)
        published += 1

        # Sleep between messages (but not after the last one)
        if idx < len(work_orders):
            time.sleep(BATCH_SLEEP_SECONDS)

    logger.info(
        f"Batch complete: {published} published, {skipped} skipped out of {len(work_orders)} total."
    )
    return 0


def main():
    parser = argparse.ArgumentParser(
        description="Publish a test WorkOrderEvent message to Pub/Sub"
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Only check topic access without publishing",
    )
    parser.add_argument(
        "-w",
        "--work-order-id",
        type=str,
        help="Use a specific work_order_id instead of generating a random one",
    )
    parser.add_argument(
        "-b",
        "--business-id",
        type=str,
        required=True,
        help="Business UUID (required when using --work-order-id to query database)",
    )
    parser.add_argument(
        "-c",
        "--count",
        type=int,
        default=1,
        help="Number of messages to publish (default: 1; only used in work_order_id mode)",
    )
    parser.add_argument(
        "-r",
        "--route-id",
        type=str,
        help="Route UUID for batch mode (requires --service-date and --business-id)",
    )
    parser.add_argument(
        "-d",
        "--service-date",
        type=str,
        help="Service date in ISO format YYYY-MM-DD for batch mode (requires --route-id and --business-id)",
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="Enable verbose/debug logging"
    )

    args = parser.parse_args()

    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)

    if not TOPIC_PATH:
        logger.error(
            "TOPIC_WO_STATUS_EVENTS environment variable is not set. Please set it and try again."
        )
        return 1

    # Check topic access first
    if not check_topic_access():
        logger.error(
            "Cannot access topic. Please check your credentials and configuration."
        )
        return 1

    if args.check_only:
        logger.info("Check completed successfully. Exiting without publishing.")
        return 0

    if args.work_order_id:
        publish_single_work_order(args.business_id, args.work_order_id, args.count)
        return 0

    # --- Batch mode: publish for all work orders on a route/service_date ---
    if args.route_id and args.service_date:
        return publish_route_batch(args.route_id, args.service_date, args.business_id)

    return 0


if __name__ == "__main__":
    exit(main())
