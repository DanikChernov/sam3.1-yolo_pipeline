import os
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Any

import pandas as pd

from google.cloud import pubsub_v1
from pydantic import ValidationError

from src.data_models import WorkOrderEvent
from src.db import (
    create_video_artifact,
    check_video_artifact_exists,
    get_driver_locations,
    set_video_artifact_status,
    set_video_artifact_file_path,
    update_video_artifact_metadata,
)
from src.trajectory_stop_detection import (
    detect_stops_dbscan,
    filter_short_stops,
    merge_nearby_stops,
    generate_stop_summary,
    find_closest_stop_to_work_order,
)
from src.retrieval_interface_samsara import request_video
import src.metrics as metrics

logger = logging.getLogger(__name__)

# --- Configuration ---
VISUALIZE_TRAJECTORY = False  # set to False in production
if VISUALIZE_TRAJECTORY:
    from src.geo_utils import convert_locations_to_dataframe, visualize_trajectory
else:
    from src.geo_utils import convert_locations_to_dataframe

PROJECT_ID = os.getenv("GOOGLE_CLOUD_PROJECT", "hh-product")
SUBSCRIPTION_ID = os.getenv("SUBSCRIPTION_WO_STATUS_EVENTS")
TRAJECTORY_TIME_WINDOW = timedelta(minutes=5)
VEHICLE_ID = os.getenv("VEHICLE_ID", "281474980532267")  # TODO: lookup from the DB
VEHICLE_ID_LIST = (
    [v.strip() for v in VEHICLE_ID.split(",")] if "," in VEHICLE_ID else [VEHICLE_ID]
)
CALIBRATION_MODE = (
    len(VEHICLE_ID_LIST) > 1
)  # if multiple vehicle IDs are provided, we're in calibration mode

# Video retrieval
PREROLL = 30  # seconds before the stop start time
POSTROLL = 28  # seconds after the stop end time

DBSCAN_EPS_METERS = 0.5  # DBSCAN epsilon parameter in meters
DBSCAN_MIN_SAMPLES = 5  # DBSCAN minimum samples parameter

# --- Pub/Sub Subscriber ---
subscriber = None
subscriber_future = None


class PermanentError(Exception):
    """Exception raised for errors that cannot be resolved by retrying."""

    pass


def process_message(message_data: dict):
    """
    Process the validated message data.
    """
    logger.debug(f"Vehicle ID list: {repr(VEHICLE_ID_LIST)}")

    work_order_id = message_data.get("work_order_id")

    if not work_order_id:
        raise PermanentError("Missing work_order_id in message data")

    row_id = check_video_artifact_exists(work_order_id)
    if (
        row_id and not CALIBRATION_MODE
    ):  # in calibration mode we want to reprocess even if artifact exists
        logger.warning(
            f"Artifact exists for work_order_id {work_order_id} (row id {row_id}), skipping"
        )
        return

    try:
        if CALIBRATION_MODE:
            logger.info(f"* Calibration mode for work_order_id {work_order_id} *")
        else:
            metadata = message_data.get("metadata", {})
            msg_source = metadata.get("source", "unknown")
            if "calibration" in msg_source:
                logger.warning(
                    f"Message source {msg_source} is calibration, but we're not in calibration mode, skipping"
                )
                return

            if row_id:
                set_video_artifact_status(row_id, "processing")
            else:
                row_id = create_video_artifact(message_data)

        # Get message timestamp
        message_timestamp = message_data.get("timestamp")
        if not isinstance(message_timestamp, datetime):
            # Convert if it's a string
            if isinstance(message_timestamp, str):
                message_timestamp = datetime.fromisoformat(
                    message_timestamp.replace("Z", "+00:00")
                )
            else:
                logger.error(f"Invalid timestamp format: {message_timestamp}")
                return

        # Get driver locations from database
        business_id = message_data.get("business_id")
        if not business_id:
            logger.error(f"Missing business_id in message data")
            return
        route_id = message_data.get("route_id")
        if not route_id:
            logger.error(f"Missing route_id in message data")
            return
        service_date = message_data.get("service_date")
        if not service_date:
            logger.error(f"Missing service_date in message data")
            return

        # Calculate the trajectory time window
        min_time = message_timestamp - TRAJECTORY_TIME_WINDOW
        max_time = message_timestamp + TRAJECTORY_TIME_WINDOW

        logger.debug(
            f"Fetching driver locations for business_id={business_id}, route_id={route_id}, "
            f"service_date={service_date}, "
            f"time_range=[{min_time.isoformat()}, {max_time.isoformat()}]"
        )

        locations = get_driver_locations(
            business_id, route_id, str(service_date), min_time, max_time
        )
        logger.debug(f"Retrieved {len(locations)} location points from database")
        if not locations:
            logger.warning(f"No location data found for work order {work_order_id}")
            set_video_artifact_status(row_id, "failed")
            return

        # Convert to DataFrame
        df: pd.DataFrame = convert_locations_to_dataframe(locations)
        if df.empty:
            logger.error(
                f"Trajectory DataFrame is empty after parsing {len(locations)} locations"
            )
            return

        # Detect stops in the trajectory
        df = detect_stops_dbscan(
            df, eps_meters=DBSCAN_EPS_METERS, min_samples=DBSCAN_MIN_SAMPLES
        )
        if df is None:
            logger.warning(f"No stops detected for work_order_id={work_order_id}")
            return
        df = filter_short_stops(df)
        if df is None:
            logger.warning(
                f"No stops remaining after filtering for work_order_id={work_order_id}"
            )
            return
        df = merge_nearby_stops(df)
        if df is None:
            logger.warning(
                f"No stops remaining after merging for work_order_id={work_order_id}"
            )
            return
        stop_summary_df = generate_stop_summary(df)

        # Get work order location coordinates
        work_order_lat = message_data.get("location_lat")
        work_order_lon = message_data.get("location_long")

        if work_order_lat is None or work_order_lon is None:
            logger.error(
                f"Missing location coordinates in message data for work_order_id={work_order_id}"
            )
            return

        # Find the stop spatially closest to the work order coordinates
        closest_stop = find_closest_stop_to_work_order(
            stop_summary_df, work_order_lat, work_order_lon
        )

        # Visualize the trajectory with map background
        if VISUALIZE_TRAJECTORY:
            visualize_trajectory(
                df,
                work_order_id,
                (work_order_lat, work_order_lon),
                closest_stop=closest_stop,
            )

        if not closest_stop:
            logger.warning(f"No stop found for work_order_id={work_order_id}")
            return

        # Convert float timestamps to datetime for logging
        start_time_dt = datetime.fromtimestamp(closest_stop["start_time"])
        end_time_dt = datetime.fromtimestamp(closest_stop["end_time"])
        logger.info(
            f"Found closest stop to work order location for work_order_id={work_order_id}: "
            f"stop_id={closest_stop['stop_id']}, "
            f"start_time={start_time_dt.isoformat()}, "
            f"end_time={end_time_dt.isoformat()}, "
            f"duration={closest_stop['duration_seconds']:.1f}s, "
            f"location=({closest_stop['avg_lat']:.6f}, {closest_stop['avg_lon']:.6f}), "
            f"distance={closest_stop.get('distance_meters', 0):.1f}m, "
            f"n_points={closest_stop['n_points']}"
        )

        # Request video from Samsara API
        # Calculate start_time and end_time with preroll/postroll
        video_start_time = datetime.fromtimestamp(
            closest_stop["start_time"], tz=timezone.utc
        ) - timedelta(seconds=PREROLL)
        video_end_time = datetime.fromtimestamp(
            closest_stop["start_time"], tz=timezone.utc
        ) + timedelta(seconds=POSTROLL)

        # Convert to ISO format UTC datetime strings
        start_time_iso = video_start_time.isoformat()
        end_time_iso = video_end_time.isoformat()

        for vehicle_id in VEHICLE_ID_LIST:
            if (
                len(VEHICLE_ID_LIST) > 1
            ):  # TODO: indicate calibration mode more expressively
                message_data["file_path"] = (
                    f"videos/{business_id}/{service_date}/{work_order_id}/calib_{vehicle_id}.mp4"
                )
                row_id = create_video_artifact(
                    message_data
                )  # we're overwriting the original `row_id` variable bc we won't be needing it any more in calib mode

            # Request video
            retrieval_id, lowres_retrieval_id, status_code, status_message = request_video(
                vehicle_id, start_time_iso, end_time_iso, business_id=business_id
            )

            # Get current UTC time for requested_at
            requested_at = datetime.now(timezone.utc).isoformat()

            metadata = {}
            if retrieval_id is not None:
                metadata["retrieval_id"] = retrieval_id
            if lowres_retrieval_id is not None:
                metadata["lowres_retrieval_id"] = lowres_retrieval_id

            # If either request succeeded:
            if len(metadata) > 0:
                metadata["requested_at"] = requested_at
                metadata["vehicle_id"] = vehicle_id
                metadata["start_time"] = start_time_iso
                metadata["end_time"] = end_time_iso
                update_video_artifact_metadata(
                    row_id,
                    status="pending",
                    metadata_json=metadata,
                )
                logger.info(
                    f"Video request successful for work_order_id={work_order_id}, vehicle_id={vehicle_id}, "
                    f"retrieval_id={retrieval_id}, lowres_retrieval_id={lowres_retrieval_id}"
                )
            else:
                error_message = (
                    status_message or "Unknown error"
                ) + f" [code {status_code}]"
                update_video_artifact_metadata(
                    row_id,
                    status="failed",
                    metadata_json={
                        "requested_at": requested_at,
                        "vehicle_id": vehicle_id,
                    },
                    error_message=error_message,
                )
                logger.warning(
                    f"Video request failed for work_order_id={work_order_id}, vehicle_id={vehicle_id}, "
                    f"status_code={status_code}, error={error_message}"
                )

    except PermanentError as e:
        logger.error(f"Permanent error processing message {work_order_id}: {e}")
        raise
    except Exception as e:
        logger.error(
            f"Error processing message for work_order_id {work_order_id}: {e}",
            exc_info=True,
        )
        # Here we catch the final exception after retries are exhausted.
        # We might want to NACK here if we want Pub/Sub to retry the whole message later.
        raise  # Re-raise to NACK the message in the callback


def callback(message: pubsub_v1.subscriber.message.Message) -> None:
    """
    Callback function to handle incoming Pub/Sub messages.
    """
    try:
        logger.info(f"Received message: {message.message_id}")
        data = message.data.decode("utf-8")
        json_data = json.loads(data)
        json_data["timestamp"] = datetime.fromisoformat(json_data["timestamp"])

        # Validate with Pydantic
        event = WorkOrderEvent(**json_data)
        # Process the event - convert model to dict, preserving datetime objects
        message_dict = event.dict()
        # Ensure timestamp is a datetime object (Pydantic may serialize it)
        if isinstance(message_dict.get("timestamp"), str):
            message_dict["timestamp"] = datetime.fromisoformat(
                message_dict["timestamp"].replace("Z", "+00:00")
            )
        process_message(message_dict)
        message.ack()
        metrics.pubsub_message("processed")
        logger.info(f"Message {message.message_id} acknowledged.")

    except json.JSONDecodeError:
        logger.error(
            f"Failed to decode JSON from message {message.message_id}, contents: {message.data}"
        )
        metrics.pubsub_message("failed")
        message.ack()
    except ValidationError as e:
        logger.error(
            f"Validation error for message {message.message_id}: {e}, contents: {message.data}"
        )
        metrics.pubsub_message("failed")
        message.ack()
    except ValueError as e:
        logger.error(
            f"Error parsing timestamp for message {message.message_id}: {e}, contents: {message.data}"
        )
        metrics.pubsub_message("failed")
        message.ack()
    except PermanentError as e:
        logger.error(
            f"Permanent error for message {message.message_id}: {e}. Acknowledging."
        )
        metrics.pubsub_message("failed")
        message.ack()
    except Exception as e:
        logger.error(f"Unexpected error processing message {message.message_id}: {e}")
        metrics.pubsub_message("failed")
        message.nack()


def start_subscriber():
    """
    Starts the Pub/Sub subscriber in a background thread.
    """
    global subscriber
    global subscriber_future

    if not PROJECT_ID or not SUBSCRIPTION_ID:
        logger.warning("Pub/Sub configuration missing. Subscriber not started.")
        return

    try:
        subscriber = pubsub_v1.SubscriberClient()
        subscriber_future = subscriber.subscribe(SUBSCRIPTION_ID, callback=callback)
        logger.info(f"Listening for messages on {SUBSCRIPTION_ID}...")
    except Exception as e:
        logger.error(f"Error initializing subscriber: {e}")
        subscriber = None
        subscriber_future = None
        return

    try:
        # result() in a thread will block that thread, keeping the subscription active
        subscriber_future.result()
    except TimeoutError:
        subscriber_future.cancel()
        subscriber_future.result()
    except Exception as e:
        # Check if it was cancelled
        if subscriber_future.cancelled():
            logger.info("Subscriber cancelled.")
        else:
            logger.error(f"Subscriber failed with: {e}")
            subscriber_future.cancel()


def shutdown_subscriber():
    """
    Shuts down the Pub/Sub subscriber gracefully.
    """
    global subscriber_future
    if subscriber_future:
        logger.info("Cancelling subscriber future...")
        subscriber_future.cancel()


def check_pubsub_access() -> str:
    """
    Checks if the Pub/Sub subscription is accessible.
    Returns a status string.
    """
    global subscriber

    try:
        if SUBSCRIPTION_ID is not None and subscriber is not None:
            return "connected"
        else:
            return "not_configured"
    except Exception as e:
        return f"error: {str(e)}"
