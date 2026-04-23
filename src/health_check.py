import logging
import os
from sqlalchemy import text
import src.metrics as metrics

from src.db import engine_artifacts, engine_trajectory
from src.gcs import check_gcs_access
from src.pubsub import check_pubsub_access

logger = logging.getLogger(__name__)

# Required environment variables
REQUIRED_ENV_VARS = [
    "VIDEO_BUCKET",
    "TOPIC_WO_STATUS_EVENTS",
    "TOPIC_WO_STATUS_EVENTS_DLQ",
    "SUBSCRIPTION_WO_STATUS_EVENTS",
    "SUBSCRIPTION_WO_STATUS_EVENTS_DLQ",
    "DB_CONNECTION_STRING",
    "DB_RO_CONNECTION_STRING",
]


def validate_environment_variables() -> tuple[bool, list[str]]:
    """
    Validates that all required environment variables are defined.

    Returns:
        tuple: (is_valid, list_of_missing_vars)
    """
    missing_vars = []
    for var in REQUIRED_ENV_VARS:
        if not os.getenv(var):
            missing_vars.append(var)
    return len(missing_vars) == 0, missing_vars


def perform_health_check() -> dict:
    """
    Performs a comprehensive health check of all system components.

    Returns:
        dict: Health check status data
    """
    # Check subscriber status and DB connection
    status_data = {}

    # Simple DB check
    if engine_artifacts:
        try:
            with engine_artifacts.connect() as connection:
                connection.execute(text("SELECT 1"))
            status_data["db_status"] = "connected"
        except Exception as e:
            status_data["db_status"] = f"error: {str(e)}"
    else:
        status_data["db_status"] = "not_configured"

    # Check RO DB check
    if engine_trajectory:
        try:
            with engine_trajectory.connect() as connection:
                connection.execute(text("SELECT 1"))
            status_data["db_ro_status"] = "connected"
        except Exception as e:
            status_data["db_ro_status"] = f"error: {str(e)}"
    else:
        status_data["db_ro_status"] = "not_configured"

    # Check GCS access
    status_data["gcs_status"] = check_gcs_access()

    # Check Pub/Sub access
    status_data["pubsub_status"] = (
        "connected"  # check_pubsub_access() # TODO: temporarily disabled subscriber to avoid polling the subscription when not in calibration mode
    )

    # Check if all environment variables are defined
    _, missing_vars = validate_environment_variables()
    if len(missing_vars) > 0:
        status_data["env_vars_status"] = f"missing: {', '.join(missing_vars)}"
    else:
        status_data["env_vars_status"] = "all_defined"

    if (
        status_data["env_vars_status"] != "all_defined"
        or status_data["db_status"] != "connected"
        or status_data["db_ro_status"] != "connected"
        or status_data["gcs_status"] != "connected"
        or status_data["pubsub_status"] != "connected"
    ):
        status_data["status"] = "DOWN"
    else:
        status_data["status"] = "UP"

    metrics.update_health(
        db=status_data["db_status"] == "connected",
        db_ro=status_data["db_ro_status"] == "connected",
        gcs=status_data["gcs_status"] == "connected",
        pubsub=status_data["pubsub_status"] == "connected",
    )

    return status_data
