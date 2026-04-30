import os
import logging
import time

from google.cloud import storage
import src.metrics as metrics
import google.api_core.exceptions
from tenacity import (
    retry,
    stop_after_attempt,
    wait_exponential,
    retry_if_exception_type,
    before_sleep_log,
)

logger = logging.getLogger(__name__)


# --- Configuration ---
GCS_BUCKET_NAME = os.getenv("VIDEO_BUCKET")


# --- Retry Strategy ---
retry_api = retry(
    stop=stop_after_attempt(5),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    retry=retry_if_exception_type(
        (
            google.api_core.exceptions.GoogleAPICallError,
            google.api_core.exceptions.RetryError,
        )
    ),
    before_sleep=before_sleep_log(logger, logging.WARNING),
)


# --- GCS Helpers ---
@retry_api
def upload_to_gcs(source_file_path: str, destination_blob_name: str) -> bool:
    """
    Uploads a file to the configured Google Cloud Storage bucket.
    """
    if not GCS_BUCKET_NAME:
        logger.error("GCS_BUCKET_NAME is not set")
        return False

    try:
        storage_client = storage.Client()
        bucket = storage_client.bucket(GCS_BUCKET_NAME)
        blob = bucket.blob(destination_blob_name)

        upload_start = time.time()
        blob.upload_from_filename(source_file_path)
        metrics.latency("gcs_upload", time.time() - upload_start)
        metrics.gcs_operation("upload", "success")

        logger.info(
            f"File {source_file_path} uploaded to {GCS_BUCKET_NAME}/{destination_blob_name}."
        )
        return True
    except Exception as e:
        logger.error(f"Failed to upload {source_file_path} to GCS: {e}")
        metrics.gcs_operation("upload", "failed")
        raise  # Re-raise to trigger retry


@retry_api
def copy_blob_in_gcs(source_blob_name: str, destination_blob_name: str) -> bool:
    """
    Copy a blob within the configured GCS bucket.
    """
    if not GCS_BUCKET_NAME:
        logger.error("GCS_BUCKET_NAME is not set")
        return False

    try:
        storage_client = storage.Client()
        bucket = storage_client.bucket(GCS_BUCKET_NAME)
        source_blob = bucket.blob(source_blob_name)
        bucket.copy_blob(source_blob, bucket, destination_blob_name)
        metrics.gcs_operation("copy", "success")
        logger.info(
            f"Copied {source_blob_name} to {destination_blob_name} "
            f"in bucket {GCS_BUCKET_NAME}"
        )
        return True
    except Exception as e:
        logger.error(
            f"Failed to copy {source_blob_name} to {destination_blob_name}: {e}"
        )
        metrics.gcs_operation("copy", "failed")
        raise


@retry_api
def download_from_gcs(source_blob_name: str, destination_file_path: str) -> bool:
    """
    Download a blob from the configured GCS bucket to a local file.
    """
    if not GCS_BUCKET_NAME:
        logger.error("GCS_BUCKET_NAME is not set")
        return False

    try:
        storage_client = storage.Client()
        bucket = storage_client.bucket(GCS_BUCKET_NAME)
        blob = bucket.blob(source_blob_name)
        blob.download_to_filename(destination_file_path)
        metrics.gcs_operation("download", "success")
        logger.info(
            f"Downloaded {GCS_BUCKET_NAME}/{source_blob_name} to {destination_file_path}"
        )
        return True
    except Exception as e:
        logger.error(f"Failed to download {source_blob_name} from GCS: {e}")
        metrics.gcs_operation("download", "failed")
        raise


def check_gcs_access() -> str:
    """
    Checks if the GCS bucket is accessible.
    Returns a status string.
    """
    try:
        storage_client = storage.Client()
        bucket = storage_client.bucket(GCS_BUCKET_NAME)
        if bucket.exists():
            return "connected"
        else:
            return "bucket_not_found"
    except Exception as e:
        return f"error: {str(e)}"
