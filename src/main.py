import logging
import os
import threading
import signal
import sys
from datetime import datetime, timezone
import time
from flask import Flask, jsonify
from prometheus_client import start_http_server
import src.metrics as metrics

# logging
import google.cloud.logging

from src.pubsub import start_subscriber, shutdown_subscriber
from src.health_check import perform_health_check, validate_environment_variables
from src.db import get_pending_video_artifacts, SessionArtifacts
from src.data_models import VideoArtifact
from src.gcs import upload_to_gcs, check_gcs_access
from src.retrieval_interface_samsara import (
    request_media_metadata,
    find_matching_video,
    parse_iso_datetime,
    download_video,
)
from sqlalchemy.orm.attributes import flag_modified

VIDEO_CHECK_PERIOD = 1  # seconds
VIDEO_CHECK_DAYS_CUTOFF = 0  # days beyond which we won't check for pending artifacts, to avoid processing very old artifacts

logger = logging.getLogger(__name__)

if "LOCAL_RUNTIME" not in os.environ:
    # Running in GCP, configure Google Cloud Logging
    client = google.cloud.logging.Client()
    client.setup_logging()  # configures the default logger
else:
    # Running locally, configure standard logging
    logging.basicConfig(
        level=logging.DEBUG, format="%(asctime)s - %(levelname)s - %(message)s"
    )
    logger.info("Running in local environment, using standard logging configuration.")

logging.basicConfig(
    level=logging.DEBUG, format="%(asctime)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

class HealthCheckFilter(logging.Filter):
    def filter(self, record):
        msg = record.getMessage()
        if ("GET /health" in msg and "200" in msg) or \
           ("GET /video_check" in msg and "200" in msg):
            return False
        return True

logging.getLogger("werkzeug").addFilter(HealthCheckFilter())

app = Flask(__name__)


# --- Configuration ---
def shutdown_handler(signum, frame):
    """
    Handles termination signals for graceful shutdown.
    """
    logger.info(f"Received signal {signum}. Initiating graceful shutdown...")
    shutdown_subscriber()
    # Allow some time for cleanup if needed, or rely on threads joining
    # Since app.run is blocking the main thread, this exit might be what stops it.
    sys.exit(0)


# --- Flask Routes ---


@app.route("/")
def hello_world():
    return "Hello, World!"


@app.route("/video_check")
def video_check():
    """
    Check pending video artifacts from the last 3 days and find matching videos.

    For each pending artifact, extracts vehicle_id, start_time, and end_time from metadata_json,
    requests available videos from Samsara API, and filters to find the best matching video.

    Returns:
        JSON response with results for each artifact processed
    """
    results = []

    # --- GCS pre-flight checks ---
    bucket_name = os.getenv("VIDEO_BUCKET")
    if not bucket_name:
        logger.error("VIDEO_BUCKET environment variable is not defined")
        return (
            jsonify({"status": "error", "message": "VIDEO_BUCKET not configured"}),
            500,
        )

    bucket_status = check_gcs_access()
    if bucket_status != "connected":
        logger.error(f"GCS bucket '{bucket_name}' is not reachable: {bucket_status}")
        return (
            jsonify(
                {
                    "status": "error",
                    "message": f"GCS bucket unreachable: {bucket_status}",
                }
            ),
            500,
        )

    try:
        # Get all pending video artifacts from the last VIDEO_CHECK_DAYS_CUTOFF days
        pending_artifacts = get_pending_video_artifacts(days=VIDEO_CHECK_DAYS_CUTOFF)
        logger.info(f"Processing {len(pending_artifacts)} pending video artifacts")
        cnt_downloaded = 0
        cnt_failed = 0
        cnt_unavailable = 0

        for artifact in pending_artifacts:
            time.sleep(VIDEO_CHECK_PERIOD)
            artifact_processing_start = time.time()

            # Check if metadata_json exists and contains required fields
            if not artifact.metadata_json:
                logger.warning(f"No metadata_json found for {artifact.id}")
                cnt_failed += 1
                continue

            metadata = artifact.metadata_json
            vehicle_id = metadata.get("vehicle_id")
            start_time_str = metadata.get("start_time")
            end_time_str = metadata.get("end_time")

            # Check if all required fields are present
            if not all([vehicle_id, start_time_str, end_time_str]):
                logger.warning(
                    f"Missing required fields in metadata_json for {artifact.id}"
                )
                cnt_failed += 1
                continue

            try:
                # Parse start_time and end_time to datetime objects
                # Handle both ISO string format and datetime objects
                # recover start_time
                if isinstance(start_time_str, str):
                    start_time = parse_iso_datetime(start_time_str)
                elif isinstance(start_time_str, datetime):
                    start_time = start_time_str
                else:
                    logger.error(
                        f"Unexpected start_time type {type(start_time_str)} for {artifact.id}"
                    )
                    cnt_failed += 1
                    continue

                # recover end_time
                if isinstance(end_time_str, str):
                    end_time = parse_iso_datetime(end_time_str)
                elif isinstance(end_time_str, datetime):
                    end_time = end_time_str
                else:
                    logger.error(
                        f"Unexpected end_time type {type(end_time_str)} for {artifact.id}"
                    )
                    cnt_failed += 1
                    continue

                # Request media metadata from Samsara API
                logger.debug(
                    f"Requesting media metadata for {artifact.id}: vehicle_id={vehicle_id}, start_time={start_time}, end_time={end_time}"
                )
                media_items = request_media_metadata(
                    vehicle_id, start_time, end_time, business_id=artifact.business_id
                )
                if not media_items:
                    logger.debug(f"No media data found for {artifact.id}")
                    cnt_unavailable += 1
                    continue

                # Filter media to find the best matching video
                logger.info(f"Filtering {len(media_items)} media items for best match")
                matching_video_info = find_matching_video(
                    media_items, start_time, end_time
                )
                if not matching_video_info:
                    logger.debug(f"No matching video URL info found for {artifact.id}")
                    cnt_unavailable += 1
                    continue

                tmp_file = download_video(matching_video_info[0])
                if not tmp_file:
                    logger.error(f"Failed to download video for {artifact.id}")
                    cnt_failed += 1
                    continue

                try:
                    upload_confirmation = upload_to_gcs(tmp_file, artifact.file_path)
                except Exception as exc:
                    logger.error(
                        f"Failed to upload video to GCS for {artifact.id}: {exc}"
                    )
                    metrics.video_downloaded("failed")
                    cnt_failed += 1
                    continue
                finally:
                    # Clean up the temporary file and directory
                    tmp_dir = os.path.dirname(tmp_file)
                    try:
                        os.remove(tmp_file)
                        os.rmdir(tmp_dir)
                    except OSError as exc:
                        logger.warning(f"Temp cleanup error: {exc}")
                    finally:
                        if not upload_confirmation:
                            logger.error(
                                f"Failed to upload video to GCS for {artifact.id}"
                            )
                            metrics.video_downloaded("failed")
                            cnt_failed += 1
                            continue

                # Update artifact metadata_json with available_at and downloaded_at
                if SessionArtifacts:
                    db = SessionArtifacts()
                    try:
                        artifact_to_update = (
                            db.query(VideoArtifact)
                            .filter(VideoArtifact.id == artifact.id)
                            .first()
                        )
                        if artifact_to_update:
                            if artifact_to_update.metadata_json is None:
                                artifact_to_update.metadata_json = {}
                            artifact_to_update.metadata_json["available_at"] = (
                                matching_video_info[1]
                            )
                            artifact_to_update.metadata_json["downloaded_at"] = (
                                datetime.now(timezone.utc).isoformat()
                            )
                            flag_modified(artifact_to_update, "metadata_json")
                            artifact_to_update.status = "completed"
                            db.commit()
                            logger.debug(
                                f"Updated metadata_json for artifact {artifact.id}"
                            )
                        else:
                            logger.warning(
                                f"Artifact {artifact.id} not found for metadata update"
                            )
                            cnt_failed += 1
                            continue
                    except Exception as e:
                        db.rollback()
                        logger.error(
                            f"Error updating artifact metadata for {artifact.id}: {e}"
                        )
                    finally:
                        db.close()
                    metrics.latency("artifact_processing", time.time() - artifact_processing_start)
                    metrics.video_downloaded("success")
                    cnt_downloaded += 1

            except Exception as e:
                logger.error(
                    f"Error processing artifact {artifact.id}: {e}", exc_info=True
                )
                cnt_failed += 1
                continue

        return (
            jsonify(
                {
                    "status": "success",
                    "processed_artifacts": len(pending_artifacts),
                    "downloaded": cnt_downloaded,
                    "failed": cnt_failed,
                    "unavailable": cnt_unavailable,
                }
            ),
            200,
        )

    except Exception as e:
        logger.error(f"Error in video_check: {e}", exc_info=True)
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route("/health")
@app.route("/health/ready")
@app.route("/health/live")
def health_check():
    status_data = perform_health_check()
    # Determine HTTP status code based on health check result
    status_code = 200 if status_data["status"] == "UP" else 503
    logger.info(f"Health check status: {status_data}")
    return jsonify(status_data), status_code


if __name__ == "__main__":
    # Validate environment variables before starting
    missing_vars = validate_environment_variables()
    if len(missing_vars) > 0:
        logger.error(
            f"Health check failed: Missing required environment variables: {', '.join(missing_vars)}"
        )
        logger.error(
            "Application will not start without all required environment variables."
        )
        sys.exit(1)

    logger.info(
        "All required environment variables are defined. Starting application..."
    )

    # Register signal handlers
    signal.signal(signal.SIGINT, shutdown_handler)
    signal.signal(signal.SIGTERM, shutdown_handler)

    # Start Prometheus metrics server on dedicated port
    metrics_port = int(os.getenv("METRICS_PORT", "9090"))
    start_http_server(metrics_port)
    logger.info(f"Prometheus metrics server started on port {metrics_port}")

    # Start subscriber in a separate thread
    subscriber_thread = threading.Thread(target=start_subscriber, daemon=True)
    subscriber_thread.start()

    # Run Flask app
    app.run(debug=True, host="0.0.0.0", port=8080)
