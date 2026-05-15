# GCS — Documentation

## Overview

`src/gcs.py` is the single access point for all Google Cloud Storage operations in the Vision Pipeline. It wraps the `google-cloud-storage` SDK with a shared retry decorator and Prometheus latency tracking.

All functions operate on the bucket configured via the `VIDEO_BUCKET` environment variable. No other module interacts with GCS directly.

---

## Position in the System

```
download_videos (Phase 1)
  ├── upload_to_gcs()    ──► gs://{VIDEO_BUCKET}/videos/{biz}/{date}/{wo_id}/{epoch}_{camera}.mp4
  └── download_from_gcs() ◄── gs://{VIDEO_BUCKET}/...  (for Phase 2 best-video selection)

download_videos (Phase 2)
  ├── download_from_gcs() ◄── per-camera artifact
  ├── (ffmpeg overlay)
  └── upload_to_gcs()    ──► gs://{VIDEO_BUCKET}/videos/{biz}/{date}/{wo_id}/video.mp4

pubsub.py / main.py
  └── check_gcs_access() ──► preflight connectivity check at startup
```

---

## Configuration

| Environment Variable | Required | Description |
|---|---|---|
| `VIDEO_BUCKET` | Yes | GCS bucket name (e.g. `hh-vision-videos-live`). Read once at module import into `GCS_BUCKET_NAME`. |

`GCS_BUCKET_NAME` is `None` if `VIDEO_BUCKET` is not set. All three mutating functions (`upload`, `copy`, `download`) return `False` immediately without raising when the bucket name is absent.

Authentication uses **Application Default Credentials** — no explicit credentials are passed to `storage.Client()`. In GKE this is the Workload Identity service account; locally it falls back to `gcloud auth application-default login`.

---

## Retry Strategy

`upload_to_gcs`, `copy_blob_in_gcs`, and `download_from_gcs` are decorated with `@retry_api`:

```python
retry_api = retry(
    stop=stop_after_attempt(5),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    retry=retry_if_exception_type((
        google.api_core.exceptions.GoogleAPICallError,
        google.api_core.exceptions.RetryError,
    )),
    before_sleep=before_sleep_log(logger, logging.WARNING),
)
```

| Parameter | Value |
|---|---|
| Max attempts | 5 |
| Backoff | Exponential, 2 s – 10 s |
| Retriable exceptions | `GoogleAPICallError`, `RetryError` |
| Non-retriable exceptions | All others (re-raised immediately after logging) |

`check_gcs_access` is **not** retried — it is a one-shot preflight probe.

---

## Function Reference

### `upload_to_gcs`

```python
def upload_to_gcs(source_file_path: str, destination_blob_name: str) -> bool
```

Uploads a local file to the configured GCS bucket.

| Parameter | Description |
|---|---|
| `source_file_path` | Absolute or relative path to the local file |
| `destination_blob_name` | Object path inside the bucket (no leading `/`) |

Returns `True` on success, `False` if `VIDEO_BUCKET` is not set. Raises (after retries) on upload failure.

**Metrics:** records `gcs_upload` latency via `src/metrics.latency()`.

**Example:**
```python
upload_to_gcs(
    "/tmp/abc123/raw.mp4",
    "videos/acme/2026-04-30/wo-uuid/1714464000_dashcamRoadFacing.mp4"
)
```

---

### `copy_blob_in_gcs`

```python
def copy_blob_in_gcs(source_blob_name: str, destination_blob_name: str) -> bool
```

Copies a blob within the same bucket. Used when a previous artifact's video can be reused without re-downloading from the provider.

| Parameter | Description |
|---|---|
| `source_blob_name` | Source object path inside the bucket |
| `destination_blob_name` | Destination object path inside the bucket |

Returns `True` on success, `False` if `VIDEO_BUCKET` is not set. Raises (after retries) on copy failure.

---

### `download_from_gcs`

```python
def download_from_gcs(source_blob_name: str, destination_file_path: str) -> bool
```

Downloads a blob from the bucket to a local file path. Used in Phase 2 of `download_videos` to retrieve the best per-camera clip before applying the ffmpeg timestamp overlay.

| Parameter | Description |
|---|---|
| `source_blob_name` | Object path inside the bucket |
| `destination_file_path` | Local path where the file will be written |

Returns `True` on success, `False` if `VIDEO_BUCKET` is not set. Raises (after retries) on download failure.

---

### `check_gcs_access`

```python
def check_gcs_access() -> str
```

Preflight connectivity probe. Called at service startup by `download_videos` — the process exits with code 1 if this does not return `"connected"`.

**Return values:**

| Value | Meaning |
|---|---|
| `"connected"` | Bucket exists and is accessible |
| `"bucket_not_found"` | Credentials are valid but the bucket does not exist |
| `"error: <message>"` | Any other exception (auth failure, network error, etc.) |

Not retried. Failures surface immediately so the caller can decide whether to abort.

---

## GCS Path Convention

Paths written by the Vision Pipeline follow this convention (defined in `download_videos`, not enforced by this module):

| Path | Written by | Description |
|---|---|---|
| `videos/{biz}/{date}/{wo_id}/{epoch}_{camera}.mp4` | Phase 1 | Per-pass, per-camera versioned clip |
| `videos/{biz}/{date}/{wo_id}/video.mp4` | Phase 2 | Canonical, lowest-cost, timestamp-overlaid clip |

`video.mp4` is overwritten each time a better video is found on a subsequent cron run.

---

## Error Handling

| Scenario | Behaviour |
|---|---|
| `VIDEO_BUCKET` not set | Returns `False` immediately; no exception |
| `GoogleAPICallError` / `RetryError` | Retried up to 5 times with exponential backoff; re-raised if all attempts fail |
| Any other exception | Logged as `ERROR`, re-raised immediately (no retry) |
| Bucket not found (`check_gcs_access`) | Returns `"bucket_not_found"` string; no exception |

---

## Dependencies

| Library | Purpose |
|---|---|
| `google-cloud-storage` | GCS SDK — `Client`, `Bucket`, `Blob` |
| `google.api_core.exceptions` | Retriable exception types |
| `tenacity` | Retry decorator |
| `src.metrics` | `latency()` for upload duration tracking |

---

## Related Documents

- [interface-contract.md](interface-contract.md) — GCS path conventions and bucket environment variable
- [download-videos-service.md](download-videos-service.md) — Primary caller: upload, download, and copy operations in Phase 1 and Phase 2
- [db.md](db.md) — `file_path` column in `VideoArtifact` stores the GCS object path written here
