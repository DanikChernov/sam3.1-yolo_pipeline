#!/usr/bin/env python3
"""
Video download, scoring, and hierarchy management script.

Polls pending video artifacts, downloads available videos from Samsara,
assigns video costs, and maintains the video hierarchy per Work Order:
- Each video is stored with its epoch timestamp: {wo_id}/{epoch_start}.mp4
- The lowest-cost video is copied as {wo_id}/video.mp4
- When a new video has lower cost, video.mp4 is overwritten

Video cost hierarchy (higher = worse):
  5. No stop, no container (highest cost)
  4. No stop + container passed (future: requires CV)
  3. Stop detected, no container info (current best without CV)
  2. Stop + container visible but far (future: requires CV)
  1. Stop + container in view during service (lowest cost, future: requires CV)

Usage:
    python -m scripts.download_videos
    python -m scripts.download_videos --days 7
    python -m scripts.download_videos --limit 100
    python -m scripts.download_videos --dry-run

Environment Variables:
    DB_CONNECTION_STRING: RW connection string for vision.video_artifacts
    DB_RO_CONNECTION_STRING: RO connection string for hh_core tables
    VIDEO_BUCKET: GCS bucket name for video storage
    ENVIRONMENT: deployment type (default: development)
"""

import os
import logging
import argparse
import subprocess
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from typing import Optional, Dict, List

from tqdm import tqdm

from sqlalchemy.orm.attributes import flag_modified

from sqlalchemy import text as sa_text
from timezonefinder import TimezoneFinder

from src.db import SessionArtifacts, SessionTrajectory, get_pending_video_artifacts
from src.data_models import VideoArtifact
from src.fleet_provider import get_provider
from src.geo_utils import parse_geo_location_ewkb
from src.gcs import upload_to_gcs, check_gcs_access, download_from_gcs

import warnings
warnings.filterwarnings("ignore", category=FutureWarning, module="google")

# --- Configuration ---
# seconds between artifact checks, None to disable
POLL_INTERVAL = None  

# Only look back this far to select the work order video sets to work on
DEFAULT_DAYS_CUTOFF = 7

# how many pending artifacts to process in one run (after grouping by WO)
DEFAULT_LIMIT = 3000

OVERLAY_TIMESTAMP = True  # set True to burn a running timestamp onto downloaded videos

# If service_date is older than this and the artifact is still in "requested" state,
# we give up on downloading it and proceed with completing the work order by selecting
# from the video alternatives that are already in "downloaded" status.
DOWNLOAD_TIMEOUT_DAYS = 3

LOGS_DIR = "logs"

# Logging setup
_console_handler = logging.StreamHandler()
_console_handler.setLevel(logging.WARNING)
_console_handler.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))
logging.basicConfig(level=logging.DEBUG, handlers=[_console_handler])
logger = logging.getLogger(__name__)

if os.getenv("LOCAL_RUNTIME"):
    _log_dir = os.path.join(os.getcwd(), LOGS_DIR)
    os.makedirs(_log_dir, exist_ok=True)
    _log_filename = os.path.join(_log_dir, f"download_videos_{int(time.time())}.log")
    _file_handler = logging.FileHandler(_log_filename)
    _file_handler.setLevel(logging.DEBUG)
    _file_handler.setFormatter(
        logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
    )
    logging.getLogger().addHandler(_file_handler)
    logger.info(f"Logging to {_log_filename}")


_tz_finder = TimezoneFinder()


def _get_wo_timezone(work_order_id: str, business_id: str) -> Optional[str]:
    """Look up the IANA timezone for a work order from its address GPS coordinates."""
    if not SessionTrajectory:
        logger.warning(f"WO {work_order_id}: RO DB not configured, cannot determine timezone")
        return None

    db = SessionTrajectory()
    try:
        db.execute(
            sa_text(
                f"SELECT set_config('app.current_business_id', '{str(business_id)}', false)"
            )
        )
        result = db.execute(
            sa_text("""
                SELECT addr.geo_location
                FROM hh_core.hh_work_order AS wo
                JOIN hh_core.hh_location AS loc
                    ON wo.location_id = loc.rowid
                JOIN hh_core.hh_address AS addr
                    ON loc.address_id = addr.rowid
                WHERE wo.rowid = :wo_id
            """),
            {"wo_id": work_order_id},
        ).fetchone()

        if not result or not result[0]:
            logger.warning(f"WO {work_order_id}: no geo_location found for timezone lookup")
            return None

        lat, lon = parse_geo_location_ewkb(result[0])
        if lat is None or lon is None:
            logger.warning(f"WO {work_order_id}: failed to parse geo_location EWKB")
            return None

        tz_name = _tz_finder.timezone_at(lat=lat, lng=lon)
        if tz_name:
            logger.info(f"WO {work_order_id}: resolved timezone {tz_name} from ({lat:.4f}, {lon:.4f})")
        else:
            logger.warning(f"WO {work_order_id}: timezonefinder returned None for ({lat:.4f}, {lon:.4f})")
        return tz_name
    except Exception as e:
        logger.error(f"WO {work_order_id}: timezone lookup failed: {e}")
        return None
    finally:
        db.close()


def video_cost(metadata: Dict) -> float:
    """
    Assign a cost to a video based on available metadata (higher = worse).

    Cost hierarchy (higher = worse):
      5. No stop, no container (highest cost)
      4. No stop + container passed (future: requires CV)
      3. Stop detected, no container info
      2. Stop + container visible but far (future: requires CV)
      1. Stop + container in view during service (future: requires CV)

    An additional penalty of service_point_distance * 0.01 is added when
    the distance from the stop to the service point is available.

    Currently without container detection, we can only distinguish:
      - 3: stop was detected near the WO
      - 5: no stop detected (pass-by or incorrect time range)
    """
    # Use pre-computed score if available from request_videos.py
    if "quality_score" in metadata:
        return metadata["quality_score"]

    # Fallback: infer from metadata
    stop_detected = metadata.get("stop_detected", False)
    base = 3 if stop_detected else 5

    # add service point distance penalty if available (encourages videos closer to the stop)
    service_point_distance = metadata.get("service_point_distance", 0)
    return base + service_point_distance * 0.01


def get_best_artifact_for_wo(work_order_id, exclude_id=None) -> Optional[Dict]:
    """
    Find the best (lowest quality_score) completed artifact for a work order.

    Returns dict with {id, quality_score, file_path} or None.
    """
    if not SessionArtifacts:
        return None

    db = SessionArtifacts()
    try:
        query = db.query(VideoArtifact).filter(
            VideoArtifact.work_order_id == work_order_id,
            VideoArtifact.status == "downloaded",
        )
        if exclude_id:
            query = query.filter(VideoArtifact.id != exclude_id)

        artifacts = query.all()
        if not artifacts:
            return None

        best = None
        best_score = float("inf")
        best_is_dashcam = False
        for art in artifacts:
            meta = art.metadata_json or {}
            score = meta.get("quality_score", 5)
            is_dashcam = meta.get("camera") == "dashcamRoadFacing"
            if score < best_score or (score == best_score and is_dashcam and not best_is_dashcam):
                best_score = score
                best = art
                best_is_dashcam = is_dashcam

        if best:
            return {
                "id": best.id,
                "quality_score": best_score,
                "file_path": best.file_path,
            }
        return None
    except Exception as e:
        logger.error(f"Error querying best artifact for WO {work_order_id}: {e}")
        return None
    finally:
        db.close()


def copy_as_primary_video(
    source_blob: str, work_order_id: str, business_id: str, service_date: str
) -> bool:
    """
    Copy a video blob to the primary video.mp4 path for a WO.

    In GCS we can't "copy" directly via the upload_to_gcs helper, so we
    download and re-upload. For the primary video, we just upload the same
    local file to the video.mp4 path.
    """
    primary_path = f"videos/{business_id}/{service_date}/{work_order_id}/video.mp4"
    # This is handled during the download flow - we upload twice from the same temp file
    return primary_path


def _file_path_with_camera(file_path: str, camera: str) -> str:
    """Insert camera name before the .mp4 extension: foo.mp4 -> foo_dashcamRoadFacing.mp4"""
    if file_path.endswith(".mp4"):
        return file_path[:-4] + f"_{camera}.mp4"
    return file_path + f"_{camera}"


def _overlay_timestamp(
    input_path: str, start_time_utc: datetime, tz_name: Optional[str] = None
) -> Optional[str]:
    """
    Burn a running timestamp overlay onto the video using ffmpeg.

    The timestamp starts at `start_time_utc` (converted to the given timezone)
    and counts up in real time with each frame. Rendered in the top-left corner
    with a black shadow behind white text for contrast on any background.

    If tz_name is None, falls back to UTC and appends " UTC" to the timestamp.

    Returns the path to the overlaid video file, or None on failure.
    """
    # Use UTC epoch; ffmpeg localtime will convert using TZ env var
    start_epoch = int(start_time_utc.timestamp())

    # When timezone is unknown, display in UTC with a label
    if tz_name is None:
        tz_name = "UTC"
        time_text = f"%{{pts\\:localtime\\:{start_epoch}}} UTC"
    else:
        time_text = f"%{{pts\\:localtime\\:{start_epoch}}}"

    # ffmpeg drawtext with pts-based timestamp:
    # - Black shadow text drawn first (offset +3, +3)
    # - White text drawn on top
    # %{pts\:localtime\:EPOCH} renders wall-clock time advancing with video PTS
    #
    # fontsize uses the ffmpeg expression `50*w/1280` so the text scales
    # proportionally with the actual video width — 50px at 1280, 75px at 1920,
    # 25px at 640, etc.  `w` and `tw` are resolved by ffmpeg at encode time so
    # no pre-read of video dimensions is needed.
    font_size_expr = "50*w/1280"

    draw_time_shadow = (
        f"drawtext=text='{time_text}':"
        f"fontsize={font_size_expr}:fontcolor=black:x=53:y=53:"
        f"font=monospace"
    )
    draw_time_white = (
        f"drawtext=text='{time_text}':"
        f"fontsize={font_size_expr}:fontcolor=white:x=50:y=50:"
        f"font=monospace"
    )
    # x=w-tw-50 right-aligns the logo with 50px padding regardless of resolution.
    # Shadow is shifted +3px right (w-tw-47) to match the timestamp shadow offset.
    draw_logo_shadow = (
        f"drawtext=text='Hauler Hero':"
        f"fontsize={font_size_expr}:fontcolor=black:x=w-tw-47:y=53:"
        f"font=monospace"
    )
    draw_logo_white = (
        f"drawtext=text='Hauler Hero':"
        f"fontsize={font_size_expr}:fontcolor=white:x=w-tw-50:y=50:"
        f"font=monospace"
    )
    vf = f"{draw_time_shadow},{draw_time_white},{draw_logo_shadow},{draw_logo_white}"

    output_fd, output_path = tempfile.mkstemp(suffix=".mp4")
    os.close(output_fd)

    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        input_path,
        "-vf",
        vf,
        "-b:v",
        "1500k",
        "-an",
        output_path,
    ]
    logger.debug(f"Running ffmpeg for timestamp overlay: {' '.join(cmd)}")

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=300,
            env={**os.environ, "TZ": tz_name},
        )
        if result.returncode != 0:
            logger.error(
                f"ffmpeg timestamp overlay failed (rc={result.returncode}): "
                f"{result.stderr[-500:]}"
            )
            try:
                os.remove(output_path)
            except OSError:
                pass
            return None
        return output_path
    except subprocess.TimeoutExpired:
        logger.error("ffmpeg timestamp overlay timed out")
        try:
            os.remove(output_path)
        except OSError:
            pass
        return None
    except FileNotFoundError:
        logger.error("ffmpeg not found — install ffmpeg to enable timestamp overlay")
        return None


def _get_video_info(file_path: str) -> Dict:
    """Get video duration (seconds) and file size (bytes) for an mp4 file."""
    info = {}

    # File size
    try:
        info["file_size_bytes"] = os.path.getsize(file_path)
    except OSError as e:
        logger.warning(f"Could not get file size for {file_path}: {e}")

    # Duration via ffprobe
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                file_path,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode == 0 and result.stdout.strip():
            info["duration_seconds"] = float(result.stdout.strip())
    except (subprocess.TimeoutExpired, FileNotFoundError, ValueError) as e:
        logger.warning(f"Could not get video duration for {file_path}: {e}")

    return info


def _download_and_upload_media_item(
    artifact: VideoArtifact,
    media_item: dict,
    file_path: str,
    quality_score: float,
    business_id,
    dry_run: bool = False,
) -> Optional[Dict]:
    """Download a single media item, overlay timestamp, and upload to GCS.

    Returns a dict with video_info (duration_seconds, file_size_bytes) on success, or None on failure.
    """
    provider = get_provider(business_id)
    descriptor = provider.download_descriptor_from_media_item(media_item, business_id)
    if not descriptor:
        logger.error(f"Artifact {artifact.id}: no download descriptor in media item")
        return None

    if dry_run:
        logger.info(
            f"[DRY RUN] Artifact {artifact.id}: would download "
            f"camera={media_item.get('input')} to {file_path}"
        )
        return {}

    tmp_file = provider.download_video(descriptor)
    if not tmp_file:
        logger.error(f"Artifact {artifact.id}: download failed for {file_path}")
        return None

    try:
        # Get video duration and file size before upload
        video_info = _get_video_info(tmp_file)

        upload_ok = upload_to_gcs(tmp_file, file_path)
        if not upload_ok:
            logger.error(f"Artifact {artifact.id}: GCS upload failed for {file_path}")
            return None

        return video_info
    finally:
        tmp_dir = os.path.dirname(tmp_file)
        try:
            os.remove(tmp_file)
            os.rmdir(tmp_dir)
        except OSError as exc:
            logger.warning(f"Temp cleanup error: {exc}")


def query_and_filter_retrieval_media(
    artifact: VideoArtifact,
) -> Optional[List[dict]]:
    """Query the Samsara retrieval API and return available media items for the artifact.

    Uses metadata["retrieval_id"] to poll the retrieval endpoint, then filters
    results to items that are "available" and whose vehicleId matches the
    artifact's metadata["vehicle_id"].

    Returns:
        List of available media item dicts, or None if missing metadata /
        no media available.
    """
    metadata = artifact.metadata_json or {}
    vehicle_id = metadata.get("vehicle_id")
    if not vehicle_id:
        logger.warning(f"Artifact {artifact.id}: missing vehicle_id in metadata")
        return None

    retrieval_id = metadata.get("retrieval_id")
    lowres_retrieval_id = metadata.get("lowres_retrieval_id")

    if not retrieval_id and not lowres_retrieval_id:
        logger.warning(f"Artifact {artifact.id}: missing both retrieval_id and lowres_retrieval_id in metadata")
        return None

    media_items = []
    for rid_label, rid in [("retrieval_id", retrieval_id), ("lowres_retrieval_id", lowres_retrieval_id)]:
        if not rid:
            continue
        logger.debug(
            f"Artifact {artifact.id}: querying {rid_label}={rid} for vehicle={vehicle_id}"
        )
        items = get_provider(artifact.business_id).get_retrieval_media(rid, artifact.business_id)
        if items:
            media_items.extend(items)

    if not media_items:
        logger.debug(f"Artifact {artifact.id}: no media available yet")
        return None

    # Filter to available items and verify vehicle ID
    available_items = []
    for item in media_items:
        if item.get("status") != "available":
            logger.debug(
                f"Artifact {artifact.id}: media item status={item.get('status')}, skipping"
            )
            continue
        if str(item.get("vehicleId")) != str(vehicle_id):
            logger.warning(
                f"Artifact {artifact.id}: vehicleId mismatch: "
                f"expected={vehicle_id}, got={item.get('vehicleId')}"
            )
            continue
        available_items.append(item)

    if not available_items:
        logger.debug(
            f"Artifact {artifact.id}: no available media items after filtering"
        )
        return None

    return available_items


def process_artifact(artifact: VideoArtifact, dry_run: bool = False) -> str:
    """
    Process a single pending artifact: query retrieval API, download, score, manage hierarchy.

    Handles multiple cameras by creating separate artifacts with camera-suffixed file paths.

    Returns status string: 'downloaded', 'unavailable', 'failed'
    """

    # if the key artifact metadata is missing, there's nothing we can do
    metadata = artifact.metadata_json or {}

    # Handle reused artifacts: copy status from the source artifact
    reused_id = metadata.get("reused_from_artifact_id")
    early_return_status: str | None = (
        None  # capture the status and return early, but after we close the DB session
    )
    if reused_id:
        db = SessionArtifacts()
        try:
            source = (
                db.query(VideoArtifact).filter(VideoArtifact.id == reused_id).first()
            )
            if source:
                # copy the master record's status, except if it's "downloading", as that's
                # highly transient and not a real status
                new_status = "requested" if source.status == "downloading" else source.status
                logger.info(
                    f"Artifact {artifact.id}: reused from {reused_id}, "
                    f"copying status '{new_status}'"
                )
                _update_artifact_status(
                    artifact.id, new_status,
                    file_path=source.file_path if new_status == "downloaded" else None,
                )
                early_return_status = new_status
            else:
                logger.error(
                    f"Artifact {artifact.id}: reused_from_artifact_id={reused_id} "
                    f"not found, failing it"
                )
                _update_artifact_status(artifact.id, "failed")
                early_return_status = "failed"
        except Exception as e:
            logger.error(
                f"Artifact {artifact.id}: error looking up reused artifact "
                f"{reused_id}: {e}"
            )
            _update_artifact_status(artifact.id, "failed")
            early_return_status = "failed"
        finally:
            db.close()

    if early_return_status:
        return early_return_status

    # Distinguish "failed" (missing metadata) from "unavailable" (not ready yet)
    if (not metadata.get("retrieval_id") and not metadata.get("lowres_retrieval_id")) or not metadata.get("vehicle_id"):
        return "failed"

    # Query Samsara API for the available retrievalID and return a list of videos (for each camera, matching the requested time range and vehicle)
    available_items = query_and_filter_retrieval_media(artifact)
    if available_items is None:
        return "unavailable"

    metadata = artifact.metadata_json or {}
    quality_score = video_cost(metadata)

    if dry_run:
        cameras = [item.get("input", "unknown") for item in available_items]
        logger.info(
            f"[DRY RUN] Artifact {artifact.id}: {len(available_items)} camera(s) available "
            f"({cameras}), score={quality_score}"
        )
        return "downloaded"

    # Sort so dashcamRoadFacing comes first (preferred for WO representation)
    available_items.sort(key=lambda x: 0 if x.get("input") == "dashcamRoadFacing" else 1)

    # Process each available media item — every camera gets its own suffixed file
    downloaded_any = False
    extra_inputs = []
    first_available_at = None
    if len(available_items) > 0:
        logger.debug(f"Num inputs: {len(available_items)}!")
    for item in available_items:
        camera_name = item.get("input", "unknown")
        available_at = item.get("availableAtTime")

        # TODO: since available_items includes both hires and lowres retrievals, we may overwrite
        # the same video from the same camera name, should it be avaialble in both resolutions. 
        # Need to fix this, but at the moment, we have not seen such cases.
        file_path = _file_path_with_camera(artifact.file_path, camera_name)
        if camera_name == "dashcamRoadFacing":
            artifact.file_path = file_path
        else:
            logger.debug(
                f"Artifact {artifact.id}: downloading additional camera '{camera_name}'"
            )
            extra_inputs.append(camera_name)

        ok = _download_and_upload_media_item(
            artifact, item, file_path, quality_score, artifact.business_id, dry_run
        )
        if ok:
            downloaded_any = True
            if first_available_at is None:
                first_available_at = available_at
        else:
            logger.warning(
                f"Artifact {artifact.id}: failed to download camera '{camera_name}'"
            )

    # Update the single artifact record with camera info and inputs
    if downloaded_any:
        primary_camera = "dashcamRoadFacing" if any(
            item.get("input") == "dashcamRoadFacing" for item in available_items
        ) else available_items[0].get("input", "unknown")
        _update_artifact_db(
            artifact.id, primary_camera, first_available_at, quality_score,
            file_path=artifact.file_path,
        )
        if extra_inputs and SessionArtifacts:
            db = SessionArtifacts()
            try:
                art = db.query(VideoArtifact).filter(VideoArtifact.id == artifact.id).first()
                if art:
                    if art.metadata_json is None:
                        art.metadata_json = {}
                    art.metadata_json["inputs"] = extra_inputs
                    flag_modified(art, "metadata_json")
                    db.commit()
                    logger.debug(
                        f"Artifact {artifact.id}: recorded extra inputs {extra_inputs}"
                    )
            except Exception as e:
                db.rollback()
                logger.error(f"Artifact {artifact.id}: failed to save inputs metadata: {e}")
            finally:
                db.close()

    return "downloaded" if downloaded_any else "failed"


def _update_artifact_status(artifact_id, status: str, error_message: str = None, file_path: str = None):
    """Update just the status of an artifact record."""
    if not SessionArtifacts:
        return

    db = SessionArtifacts()
    try:
        artifact_to_update = (
            db.query(VideoArtifact).filter(VideoArtifact.id == artifact_id).first()
        )
        if not artifact_to_update:
            logger.warning(f"Artifact {artifact_id}: not found for status update")
            return

        artifact_to_update.status = status
        if error_message is not None:
            artifact_to_update.error_message = error_message
        if file_path is not None:
            artifact_to_update.file_path = file_path
        db.commit()
        logger.info(f"Artifact {artifact_id}: status set to {status}")
    except Exception as e:
        db.rollback()
        logger.error(f"Artifact {artifact_id}: DB status update error: {e}")
    finally:
        db.close()


def _claim_artifacts(artifact_ids: List) -> int:
    """Bulk-update artifacts from 'requested' to 'downloading' to prevent parallel grabs.

    Only updates artifacts that are still in 'requested' status, so concurrent
    processes won't claim the same artifacts.

    Returns the number of rows actually updated.
    """
    if not SessionArtifacts or not artifact_ids:
        return 0

    db = SessionArtifacts()
    try:
        updated = (
            db.query(VideoArtifact)
            .filter(
                VideoArtifact.id.in_(artifact_ids),
                VideoArtifact.status == "requested",
            )
            .update({"status": "downloading"}, synchronize_session=False)
        )
        db.commit()
        logger.info(
            f"Claimed {updated}/{len(artifact_ids)} artifacts "
            f"(set status to 'downloading')"
        )
        if updated < len(artifact_ids):
            logger.warning(
                f"{len(artifact_ids) - updated} artifact(s) were already claimed "
                f"by another process"
            )
        return updated
    except Exception as e:
        db.rollback()
        logger.error(f"Failed to claim artifacts: {e}")
        return 0
    finally:
        db.close()


def _update_artifact_db(
    artifact_id, camera_name: str, available_at: Optional[str], quality_score: float,
    file_path: Optional[str] = None,
):
    """Update the original artifact record with camera, available_at, and completion status."""
    if not SessionArtifacts:
        return

    db = SessionArtifacts()
    try:
        artifact_to_update = (
            db.query(VideoArtifact).filter(VideoArtifact.id == artifact_id).first()
        )
        if not artifact_to_update:
            logger.warning(f"Artifact {artifact_id}: not found for update")
            return

        if artifact_to_update.metadata_json is None:
            artifact_to_update.metadata_json = {}
        if file_path is not None:
            artifact_to_update.file_path = file_path
        artifact_to_update.metadata_json["camera"] = camera_name
        artifact_to_update.metadata_json["available_at"] = available_at
        artifact_to_update.metadata_json["downloaded_at"] = datetime.now(
            timezone.utc
        ).isoformat()
        artifact_to_update.metadata_json["quality_score"] = quality_score
        flag_modified(artifact_to_update, "metadata_json")
        artifact_to_update.status = "downloaded"
        db.commit()
        logger.info(
            f"Artifact {artifact_id}: downloaded, camera={camera_name}, "
            f"score={quality_score}"
        )
    except Exception as e:
        db.rollback()
        logger.error(f"Artifact {artifact_id}: DB update error: {e}")
    finally:
        db.close()



def _count_pending_for_wo(work_order_id: str) -> int:
    """Return the number of artifacts not yet downloaded for a work order.

    Counts artifacts in any non-terminal state (e.g. 'requested', 'downloading').
    A WO is fully done when this returns 0.
    """
    if not SessionArtifacts:
        return -1

    db = SessionArtifacts()
    try:
        # Warn if any artifacts are already 'completed' — means the WO was
        # finalized prematurely while we're still processing its artifacts.
        completed_count = (
            db.query(VideoArtifact)
            .filter(
                VideoArtifact.work_order_id == work_order_id,
                VideoArtifact.status == "completed",
            )
            .count()
        )
        if completed_count > 0:
            warning_msg = (
                f"found {completed_count} artifact(s) already in 'completed' "
                f"status — WO may have been finalized prematurely"
            )
            logger.warning(f"WO {work_order_id}: {warning_msg}")

            # Mark all still-pending artifacts for this WO as failed (except 'downloaded' ones, as the 
            # work for them was already done, and they've landed)
            pending_artifacts = (
                db.query(VideoArtifact)
                .filter(
                    VideoArtifact.work_order_id == work_order_id,
                    VideoArtifact.status.in_(["requested", "downloading"])
                )
                .all()
            )
            for art in pending_artifacts:
                art.status = "failed"
                art.error_message = warning_msg
            if pending_artifacts:
                db.commit()
                logger.warning(
                    f"WO {work_order_id}: marked {len(pending_artifacts)} "
                    f"pending artifact(s) as failed due to premature completion"
                )
            return -1

        count = (
            db.query(VideoArtifact)
            .filter(
                VideoArtifact.work_order_id == work_order_id,
                VideoArtifact.status.in_(["requested", "downloading"]),
            )
            .count()
        )
        return count
    except Exception as e:
        logger.error(f"WO {work_order_id}: error counting pending artifacts: {e}")
        return -1
    finally:
        db.close()


def _timeout_pending_for_wo(work_order_id: str) -> int:
    """Mark all pending artifacts ('requested' or 'downloading') for a work order as 'timed-out'.

    Returns the number of artifacts updated, or -1 on error.
    """
    if not SessionArtifacts:
        return 0

    db = SessionArtifacts()
    try:
        updated = (
            db.query(VideoArtifact)
            .filter(
                VideoArtifact.work_order_id == work_order_id,
                VideoArtifact.status.in_(["requested", "downloading"]),
            )
            .update({"status": "timed-out"}, synchronize_session=False)
        )
        db.commit()
        if updated:
            logger.info(
                f"WO {work_order_id}: marked {updated} artifact(s) as timed-out"
            )
        return updated
    except Exception as e:
        db.rollback()
        logger.error(f"WO {work_order_id}: error timing out artifacts: {e}")
        return -1
    finally:
        db.close()


def _select_and_copy_best_video(work_order_id: str, dry_run: bool = False):
    """
    Among all 'downloaded' artifacts for this work order, find the lowest-cost
    video, copy it as video.mp4, and create a new artifact record referencing
    the source artifact.
    """
    if not SessionArtifacts:
        return

    db = SessionArtifacts()
    try:
        downloaded_artifacts = (
            db.query(VideoArtifact)
            .filter(
                VideoArtifact.work_order_id == work_order_id,
                VideoArtifact.status == "downloaded",
            )
            .all()
        )

        if not downloaded_artifacts:
            logger.warning(
                f"WO {work_order_id}: no downloaded artifacts found for selection"
            )
            return

        # Find the lowest cost artifact
        best = None
        best_score = float("inf")
        for art in downloaded_artifacts:
            score = video_cost(art.metadata_json or {})
            if score < best_score:
                best_score = score
                best = art

        if best is None:
            return

        # Build video.mp4 path from the WO's own identity, not from the
        # winning artifact's file_path (which may point to another WO's dir).
        primary_path = (
            f"videos/{best.business_id}/{best.service_date}/{work_order_id}/video.mp4"
        )

        if dry_run:
            logger.info(
                f"[DRY RUN] WO {work_order_id}: would copy {best.file_path} "
                f"as {primary_path} (score={best_score}) and create artifact record"
            )
            return

        # Download best video from GCS, apply timestamp overlay, upload as video.mp4
        tmp_fd, tmp_download = tempfile.mkstemp(suffix=".mp4")
        os.close(tmp_fd)
        overlaid_file = None
        try:
            if not download_from_gcs(str(best.file_path), tmp_download):
                logger.error(
                    f"WO {work_order_id}: failed to download {best.file_path} from GCS"
                )
                return

            upload_file = tmp_download
            if OVERLAY_TIMESTAMP:
                best_meta = best.metadata_json or {}
                start_time_str = best_meta.get("start_time")
                if start_time_str:
                    start_time_utc = datetime.fromisoformat(start_time_str)
                    if start_time_utc.tzinfo is None:
                        start_time_utc = start_time_utc.replace(tzinfo=timezone.utc)
                    wo_tz = _get_wo_timezone(work_order_id, str(best.business_id))
                    overlaid_file = _overlay_timestamp(tmp_download, start_time_utc, tz_name=wo_tz)
                    if overlaid_file:
                        upload_file = overlaid_file
                    else:
                        logger.warning(
                            f"WO {work_order_id}: timestamp overlay failed, "
                            f"uploading video without overlay"
                        )
                else:
                    logger.warning(
                        f"WO {work_order_id}: no start_time in metadata, "
                        f"uploading video without timestamp overlay"
                    )

            if not upload_to_gcs(upload_file, primary_path):
                logger.error(f"WO {work_order_id}: failed to upload video.mp4 to GCS")
                return
        finally:
            try:
                os.remove(tmp_download)
                if overlaid_file:
                    os.remove(overlaid_file)
            except OSError:
                pass

        # Create a new artifact record for the primary video
        new_metadata = {
            "source_artifact": str(best.id),
            "quality_score": best_score,
        }
        new_artifact = VideoArtifact(
            work_order_id=best.work_order_id,
            business_id=best.business_id,
            route_id=best.route_id,
            account_id=best.account_id,
            service_date=best.service_date,
            file_path=primary_path,
            status="completed",
            duration_seconds=best.duration_seconds,
            file_size_bytes=best.file_size_bytes,
            metadata_json=new_metadata,
        )
        db.add(new_artifact)
        db.commit()
        logger.info(
            f"WO {work_order_id}: copied {best.file_path} as video.mp4 "
            f"(score={best_score}), created artifact {new_artifact.id} "
            f"(source_artifact={best.id})"
        )
    except Exception as e:
        db.rollback()
        logger.error(f"WO {work_order_id}: error in video selection: {e}")
    finally:
        db.close()


def process_wo_group(
    wo_id: str, artifacts: List[VideoArtifact], dry_run: bool = False
) -> Dict[str, int]:
    """
    Process a group of pending artifacts that share the same work_order_id.

    Phase 0: Check WO health — skip entirely if already completed.
    Phase 1: Download each artifact and mark as 'downloaded'.
    Phase 2: Only if ALL artifacts for this WO are downloaded (none remain
             'requested' in DB), select the lowest-cost video, copy it as
             video.mp4, and create a new 'completed' artifact referencing the
             source.

    Returns dict with counts: {downloaded, unavailable, failed}
    """
    counts = {"downloaded": 0, "unavailable": 0, "failed": 0}
    completed_artifacts = []

    requested = [a for a in artifacts if str(a.status) == "downloading"]
    already_downloaded = [a for a in artifacts if str(a.status) == "downloaded"]

    logger.info(
        f"WO {wo_id}: processing group of {len(artifacts)} artifact(s) "
        f"({len(requested)} requested, {len(already_downloaded)} already downloaded)"
    )

    # Phase 0: Check WO health before doing any work
    remaining = _count_pending_for_wo(wo_id)
    if remaining < 0:
        logger.warning(
            f"WO {wo_id}: WO already completed or unhealthy, skipping all processing"
        )
        return counts

    # Phase 1: Download each requested artifact
    for artifact in requested:
        if POLL_INTERVAL is not None:
            time.sleep(POLL_INTERVAL)
        try:
            status = process_artifact(artifact, dry_run=dry_run)
            counts[status] = counts.get(status, 0) + 1
            if status == "downloaded":
                completed_artifacts.append(artifact)
            elif status == "unavailable":
                # Not yet available on Samsara — revert to "requested" so a
                # future run (or parallel process) can pick it up again.
                _update_artifact_status(artifact.id, "requested")
            elif status == "failed":
                _update_artifact_status(artifact.id, "failed", error_message="Failed to download")
        except Exception as e:
            logger.error(f"Error processing artifact {artifact.id}: {e}", exc_info=True)
            counts["failed"] += 1
            _update_artifact_status(artifact.id, "failed", error_message="Failed to download")

    # Include previously downloaded artifacts in the completed set for selection
    completed_artifacts.extend(already_downloaded)

    # Phase 2: Only select best video if ALL artifacts for this WO are downloaded
    # Determine the service date from the first artifact in the group
    service_date = artifacts[0].service_date
    service_date_past = (
        service_date < date.today() - timedelta(days=DOWNLOAD_TIMEOUT_DAYS)
        if service_date
        else False
    )

    if completed_artifacts or service_date_past:
        remaining = _count_pending_for_wo(wo_id)
        if remaining < 0:
            logger.warning(
                f"WO {wo_id}: could not check remaining artifacts, skipping selection"
            )
        elif remaining > 0 and service_date_past:
            # Service date is stale — time out remaining artifacts and proceed
            logger.debug(
                f"WO {wo_id}: service_date={service_date} is >{DOWNLOAD_TIMEOUT_DAYS} days old, "
                f"timing out {remaining} remaining artifact(s)"
            )
            if not dry_run:
                _timeout_pending_for_wo(wo_id)
            _select_and_copy_best_video(wo_id, dry_run=dry_run)
        elif remaining > 0:
            logger.debug(
                f"WO {wo_id}: {remaining} artifact(s) still pending, "
                f"deferring video selection"
            )
        else:
            logger.debug(
                f"WO {wo_id}: all artifacts downloaded, proceeding to video selection"
            )
            _select_and_copy_best_video(wo_id, dry_run=dry_run)

    return counts


def run_batch(
    work_order_id: Optional[str] = None,
    days: int = DEFAULT_DAYS_CUTOFF,
    limit: int = DEFAULT_LIMIT,
    dry_run: bool = False,
) -> dict:
    """
    Core batch processing logic. Polls pending artifacts, downloads available
    videos, scores them, and manages the video.mp4 hierarchy per Work Order.

    Args:
        work_order_id: If set, process only artifacts for this work order.
        days: How many days back to look for pending artifacts.
        limit: Max number of artifacts to process in one run.
        dry_run: Check availability but skip download/upload.

    Returns:
        Summary dict: {"downloaded": N, "unavailable": N, "failed": N,
                       "total_artifacts": N, "total_work_orders": N}

    Raises:
        RuntimeError: If VIDEO_BUCKET is unset or GCS is unreachable (unless dry_run).
        RuntimeError: If the database is not configured.
    """
    if not dry_run:
        bucket_name = os.getenv("VIDEO_BUCKET")
        if not bucket_name:
            raise RuntimeError("VIDEO_BUCKET environment variable is not set")
        bucket_status = check_gcs_access()
        if bucket_status != "connected":
            raise RuntimeError(f"GCS bucket '{bucket_name}' not reachable: {bucket_status}")

    if work_order_id:
        if not SessionArtifacts:
            raise RuntimeError("Database not configured")
        db = SessionArtifacts()
        try:
            artifacts = (
                db.query(VideoArtifact)
                .filter(
                    VideoArtifact.work_order_id == work_order_id,
                    VideoArtifact.status.in_(["requested", "downloaded"]),
                )
                .order_by(VideoArtifact.created_at.asc())
                .all()
            )
        finally:
            db.close()
        requested_ids = [a.id for a in artifacts if str(a.status) == "requested"]
        if requested_ids and not dry_run:
            _claim_artifacts(requested_ids)
            for a in artifacts:
                if str(a.status) == "requested":
                    a.status = "downloading"
    else:
        requested_artifacts = get_pending_video_artifacts(days=days, limit=limit)
        requested_ids = [a.id for a in requested_artifacts]
        if requested_ids and not dry_run:
            _claim_artifacts(requested_ids)
            for a in requested_artifacts:  # TODO: do this in _claim_artifacts()
                a.status = "downloading"

        wo_ids = {str(a.work_order_id) for a in requested_artifacts}
        logger.info(f"Found {len(requested_artifacts)} requested artifacts across {len(wo_ids)} work orders")
        downloaded_artifacts = []
        if wo_ids and SessionArtifacts:
            db = SessionArtifacts()
            try:
                downloaded_artifacts = (
                    db.query(VideoArtifact)
                    .filter(
                        VideoArtifact.work_order_id.in_(wo_ids),
                        VideoArtifact.status == "downloaded",
                    )
                    .all()
                )
            finally:
                db.close()

        seen_ids = set()
        artifacts = []
        for a in requested_artifacts + downloaded_artifacts:
            if a.id not in seen_ids:
                seen_ids.add(a.id)
                artifacts.append(a)
            else:
                logger.warning(f"Duplicate artifact ID {a.id} in requested/downloaded merge!")

    if not artifacts:
        logger.info("No pending artifacts found")
        return {"downloaded": 0, "unavailable": 0, "failed": 0, "total_artifacts": 0, "total_work_orders": 0}

    requested_count = sum(1 for a in artifacts if str(a.status) == "downloading")
    downloaded_count = sum(1 for a in artifacts if str(a.status) == "downloaded")
    logger.info(
        f"Processing {len(artifacts)} artifacts "
        f"({requested_count} requested, {downloaded_count} already downloaded)"
    )

    wo_groups: Dict[str, List[VideoArtifact]] = {}
    for artifact in artifacts:
        wo_id = str(artifact.work_order_id)
        wo_groups.setdefault(wo_id, []).append(artifact)

    cnt_downloaded = 0
    cnt_unavailable = 0
    cnt_failed = 0

    for wo_id, group_artifacts in wo_groups.items():
        counts = process_wo_group(wo_id, group_artifacts, dry_run=dry_run)
        cnt_downloaded += counts["downloaded"]
        cnt_unavailable += counts["unavailable"]
        cnt_failed += counts["failed"]

    logger.info(
        f"\nDownload complete: {cnt_downloaded} downloaded, "
        f"{cnt_unavailable} unavailable, {cnt_failed} failed "
        f"out of {len(artifacts)} artifacts "
        f"across {len(wo_groups)} work order(s)"
    )

    return {
        "downloaded": cnt_downloaded,
        "unavailable": cnt_unavailable,
        "failed": cnt_failed,
        "total_artifacts": len(artifacts),
        "total_work_orders": len(wo_groups),
    }


def main():
    parser = argparse.ArgumentParser(
        description="Poll, download, score, and manage video hierarchy for pending artifacts"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Check availability but skip download/upload",
    )
    parser.add_argument(
        "-w",
        "--work-order",
        type=str,
        default=None,
        help="Process only artifacts for this work order ID",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=DEFAULT_DAYS_CUTOFF,
        help=f"How many days back to look for pending artifacts (default: {DEFAULT_DAYS_CUTOFF})",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help=f"Max artifacts to process in one run (default: {DEFAULT_LIMIT})",
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="Enable debug logging"
    )

    args = parser.parse_args()

    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)
        _console_handler.setLevel(logging.DEBUG)

    try:
        result = run_batch(
            work_order_id=args.work_order,
            days=args.days,
            limit=args.limit,
            dry_run=args.dry_run,
        )
    except RuntimeError as e:
        logger.error(str(e))
        return 1

    if args.verbose and result["total_artifacts"] > 0:
        import csv
        if args.work_order and SessionArtifacts:
            db = SessionArtifacts()
            try:
                rows = db.query(VideoArtifact.id).filter(VideoArtifact.work_order_id == args.work_order).all()
                requested_ids_for_csv = [r[0] for r in rows]
            finally:
                db.close()
            with open("artifact_id.csv", "w", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(["artifact_id"])
                for aid in requested_ids_for_csv:
                    writer.writerow([aid])
            logger.debug(f"Wrote {len(requested_ids_for_csv)} artifact IDs to artifact_id.csv")

    return 0


if __name__ == "__main__":
    exit(main())
