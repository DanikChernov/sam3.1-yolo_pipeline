import os
import logging
import time
from typing import List, Dict, Any
import uuid
from datetime import date, datetime, timedelta, timezone

from google.cloud import secretmanager
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.exc import OperationalError, DisconnectionError
from tenacity import (
    retry,
    stop_after_attempt,
    wait_exponential,
    retry_if_exception_type,
    before_sleep_log,
)

from src.data_models import VideoArtifact, DriverLocation
import src.metrics as metrics

logger = logging.getLogger(__name__)

# --- Configuration ---
DB_CONNECTION_STRING = os.getenv("DB_CONNECTION_STRING")
DB_RO_CONNECTION_STRING = os.getenv("DB_RO_CONNECTION_STRING")

# --- Database Setup ---

# RW Connection
engine_artifacts = None
SessionArtifacts = None

if DB_CONNECTION_STRING:
    try:
        engine_artifacts = create_engine(DB_CONNECTION_STRING)
        SessionArtifacts = sessionmaker(
            autocommit=False, autoflush=False, bind=engine_artifacts
        )
        logger.info("Database engine_artifacts (RW) created.")
    except Exception as e:
        logger.error(f"Failed to create database engine_artifacts (RW): {e}")

# RO Connection
engine_trajectory = None
SessionTrajectory = None

if DB_RO_CONNECTION_STRING:
    try:
        engine_trajectory = create_engine(DB_RO_CONNECTION_STRING)
        SessionTrajectory = sessionmaker(
            autocommit=False, autoflush=False, bind=engine_trajectory
        )
        logger.info("Database engine (RO) created.")
    except Exception as e:
        logger.error(f"Failed to create database engine (RO): {e}")


# --- Retry Strategy ---
retry_db = retry(
    stop=stop_after_attempt(5),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    retry=retry_if_exception_type((OperationalError, DisconnectionError)),
    before_sleep=before_sleep_log(logger, logging.WARNING),
)


# --- Database Queries ---
@retry_db
def get_driver_locations(
    business_id: uuid.UUID,
    route_id: uuid.UUID,
    service_date: str,
    min_timestamp: datetime,
    max_timestamp: datetime,
) -> List[Dict[str, Any]]:
    """
    Selects geo_location and location_timestamp from driver_location table.
    """
    if not SessionTrajectory:
        logger.error("RO Database not configured.")
        return []

    # Convert datetime objects to epoch milliseconds
    min_timestamp_ms = int(min_timestamp.timestamp() * 1000)
    max_timestamp_ms = int(max_timestamp.timestamp() * 1000)

    db = SessionTrajectory()
    try:
        db.execute(
            text(
                f"select set_config('app.current_business_id', '{str(business_id)}', false)"
            )
        )
    except Exception as e:
        logger.error(f"Error setting business_id config: {e}")
    try:
        # Assuming service_date string is YYYY-MM-DD
        query = db.query(
            DriverLocation.geo_location, DriverLocation.location_timestamp
        ).filter(
            DriverLocation.business_id == business_id,
            DriverLocation.route_id == route_id,
            DriverLocation.service_date == service_date,
            DriverLocation.location_timestamp >= min_timestamp_ms,
            DriverLocation.location_timestamp <= max_timestamp_ms,
        )

        # Log the raw SQL version of the query
        raw_sql = str(
            query.statement.compile(
                bind=engine_trajectory, compile_kwargs={"literal_binds": True}
            )
        )
        logger.info(f"Raw SQL query: {raw_sql}")

        query_start = time.time()
        rows = query.all()
        metrics.latency("db_driver_locations", time.time() - query_start)

        results = []
        for loc, ts in rows:
            # expecting geo_location to be a string in PostGIS EWKT format, location_timestamp to be a unix timestamp in milliseconds
            results.append({"geo_location": loc, "location_timestamp": ts})
        return results

    except Exception as e:
        logger.error(f"Error querying driver locations: {e}")
        raise  # Re-raise to trigger retry
    finally:
        db.close()


@retry_db
def check_video_artifact_exists(work_order_id: uuid.UUID) -> uuid.UUID | None:
    """
    Checks if a video artifact already exists for the given work order.
    Returns the row ID if it exists, otherwise None.
    """

    if not SessionArtifacts:
        logger.warning("No database session available for check.")
        return None

    db = SessionArtifacts()
    try:
        row = (
            db.query(VideoArtifact.id)
            .filter(
                VideoArtifact.work_order_id == work_order_id,
            )
            .first()
        )
        return row[0] if row else None
    except Exception as e:
        logger.error(f"Error checking video artifact existence: {e}")
        raise
    finally:
        db.close()


@retry_db
def create_video_artifact(message_data: dict) -> uuid.UUID | None:
    """
    Creates a VideoArtifact record in the database with retry logic.
    Returns the row ID of the created record, or None if the DB is not configured.
    """
    if not SessionArtifacts:
        logger.error("Database not configured, skipping DB insertion.")
        return None

    db = SessionArtifacts()
    try:
        # Create VideoArtifact record
        artifact = VideoArtifact(
            work_order_id=message_data["work_order_id"],
            business_id=message_data["business_id"],
            route_id=message_data["route_id"],
            account_id=message_data["account_id"],
            service_date=message_data["service_date"],
            file_path=message_data["file_path"],
            status="processing",
            metadata_json=message_data.get("metadata", {}),
        )
        db.add(artifact)
        db.commit()
        row_id = artifact.id
        logger.info(
            f"Created video artifact record id={row_id} for work_order_id: {message_data.get('work_order_id')}"
        )
        return row_id
    except Exception as e:
        db.rollback()
        logger.error(f"DB Error creating video artifact: {e}")
        raise  # Re-raise for retry
    finally:
        db.close()


@retry_db
def set_video_artifact_status(
    row_id: uuid.UUID, status: str, error_message: str = None
):
    """
    Sets the status of a video artifact record in the database with retry logic.
    If status is "failed" and error_message is provided, also sets the error_message field.
    """
    if not SessionArtifacts:
        logger.error("Database not configured, skipping DB update.")
        return

    db = SessionArtifacts()
    try:
        artifact = (
            db.query(VideoArtifact)
            .filter(
                VideoArtifact.id == row_id,
            )
            .first()
        )

        if artifact:
            artifact.status = status
            if status == "failed" and error_message is not None:
                artifact.error_message = error_message
            db.commit()
            logger.info(
                f"Updated video artifact status to '{status}' for row_id: {row_id}"
            )
        else:
            logger.warning(f"Video artifact not found for row_id: {row_id}")
    except Exception as e:
        db.rollback()
        logger.error(f"DB Error updating video artifact status: {e}")
        raise  # Re-raise for retry
    finally:
        db.close()


@retry_db
def set_video_artifact_file_path(row_id: uuid.UUID, file_path: str):
    """
    Sets the file_path of a video artifact record in the database with retry logic.
    """
    if not SessionArtifacts:
        logger.error("Database not configured, skipping DB update.")
        return

    db = SessionArtifacts()
    try:
        artifact = (
            db.query(VideoArtifact)
            .filter(
                VideoArtifact.id == row_id,
            )
            .first()
        )

        if artifact:
            artifact.file_path = file_path
            db.commit()
            logger.info(
                f"Updated video artifact file_path to '{file_path}' for row_id: {row_id}"
            )
        else:
            logger.warning(f"Video artifact not found for row_id: {row_id}")
    except Exception as e:
        db.rollback()
        logger.error(f"DB Error updating video artifact file_path: {e}")
        raise  # Re-raise for retry
    finally:
        db.close()


@retry_db
def prepend_video_artifact_file_path(work_order_id: uuid.UUID, prefix: str):
    """
    Prepends a prefix to the existing file_path of a video artifact record in the database with retry logic.
    Reads the current file_path, prepends the prefix, then commits the change.
    """
    if not SessionArtifacts:
        logger.error("Database not configured, skipping DB update.")
        return

    db = SessionArtifacts()
    try:
        artifact = (
            db.query(VideoArtifact)
            .filter(
                VideoArtifact.work_order_id == work_order_id,
            )
            .first()
        )

        if artifact:
            current_path = artifact.file_path or ""
            artifact.file_path = prefix + current_path
            db.commit()
            logger.info(
                f"Prepended '{prefix}' to video artifact file_path for work_order_id: {work_order_id}, "
                f"new file_path: '{artifact.file_path}'"
            )
        else:
            logger.warning(
                f"Video artifact not found for work_order_id: {work_order_id}"
            )
    except Exception as e:
        db.rollback()
        logger.error(f"DB Error prepending video artifact file_path: {e}")
        raise  # Re-raise for retry
    finally:
        db.close()


@retry_db
def update_video_artifact_metadata(
    row_id: uuid.UUID,
    status: str,
    metadata_json: Dict[str, Any] = None,
    error_message: str = None,
    file_path: str = None,
):
    """
    Updates the metadata_json, status, and error_message of a video artifact record in the database with retry logic.
    """
    if not SessionArtifacts:
        logger.error("Database not configured, skipping DB update.")
        return

    db = SessionArtifacts()
    try:
        artifact = (
            db.query(VideoArtifact)
            .filter(
                VideoArtifact.id == row_id,
            )
            .first()
        )

        if artifact:
            artifact.status = status
            if metadata_json is not None:
                # Merge with existing metadata_json if it exists
                if artifact.metadata_json:
                    artifact.metadata_json.update(metadata_json)
                    # Mark the field as modified so SQLAlchemy detects the change
                    flag_modified(artifact, "metadata_json")
                else:
                    artifact.metadata_json = metadata_json
            logger.debug(f"Updated metadata_json: {artifact.metadata_json}")
            if file_path is not None:
                artifact.file_path = file_path
            artifact.error_message = error_message or None  # keep the last message only
            db.commit()
            logger.info(
                f"Updated video artifact metadata for row_id: {row_id}, status: {status}"
            )
        else:
            logger.warning(f"Video artifact not found for row_id: {row_id}")
    except Exception as e:
        db.rollback()
        logger.error(f"DB Error updating video artifact metadata: {e}")
        raise  # Re-raise for retry
    finally:
        db.close()


@retry_db
def get_business_name(business_id: uuid.UUID) -> str | None:
    """
    Look up the business_name from hh_core.hh_business by business_id (rowid).

    Returns:
        The business_name string, or None if not found / DB not configured.
    """
    if not SessionTrajectory:
        logger.error("RO Database not configured.")
        return None

    db = SessionTrajectory()
    try:
        result = db.execute(
            text("SELECT business_name FROM hh_core.hh_business WHERE rowid = :bid"),
            {"bid": str(business_id)},
        ).fetchone()
        if result:
            return result[0]
        logger.warning(f"No business found for business_id={business_id}")
        return None
    except Exception as e:
        logger.error(f"Error looking up business name for {business_id}: {e}")
        raise  # Re-raise for retry
    finally:
        db.close()


@retry_db
def get_fleet_provider(business_id: uuid.UUID) -> str | None:
    """Look up the fleet_provider from hh_core.hh_business by business_id."""
    if not SessionTrajectory:
        logger.error("RO Database not configured.")
        return None
    db = SessionTrajectory()
    try:
        result = db.execute(
            text("SELECT fleet_provider FROM hh_core.hh_business WHERE rowid = :bid"),
            {"bid": str(business_id)},
        ).fetchone()
        if result:
            return result[0]
        logger.warning(f"No fleet_provider found for business_id={business_id}")
        return None
    except Exception as e:
        logger.error(f"Error looking up fleet_provider for {business_id}: {e}")
        raise
    finally:
        db.close()


@retry_db
def get_pending_video_artifacts(days: int = 3, limit: int = 50) -> List[VideoArtifact]:
    """
    Retrieves video artifact records with status 'pending' created over the last N days.

    Args:
        days: Number of days to look back (default: 3)
        limit: Maximum number of records to return (default: 50)

    Returns:
        List of VideoArtifact records
    """
    if days <= 0:
        logger.debug(f"Invalid 'days' parameter: {days}")
        return []
    
    if not SessionArtifacts:
        logger.error("Database not configured.")
        return []

    db = SessionArtifacts()
    try:
        cutoff_date = datetime.now(timezone.utc) - timedelta(days=days)
        # Use randdom() order so parallel processes
        # are less likely to grab the same artifacts and that on repeated runs of this script
	# we don't latch on the same set of artifacts that may not be available for download yet
        artifacts = (
            db.query(VideoArtifact)
            .from_statement(
                text(
                    "SELECT * FROM vision.video_artifacts "
                    "WHERE status = 'requested' "
                    "AND service_date >= :cutoff "
		    "ORDER BY random()"
                    "LIMIT :lim"
                )
            )
            .params(cutoff=cutoff_date, lim=limit)
            .all()
        )
        logger.info(
            f"Found {len(artifacts)} pending video artifacts from the last {days} days"
        )
        return artifacts
    except Exception as e:
        logger.error(f"Error querying pending video artifacts: {e}")
        raise  # Re-raise for retry
    finally:
        db.close()
