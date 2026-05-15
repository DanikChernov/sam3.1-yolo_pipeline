# Vision Pipeline — Interface Contract

This document defines the interface contract for all fleet-provider integration modules in the Vision Pipeline. It covers three implemented providers (Samsara, Motive, GeoTab) and the unified routing layer.

---

## 1. Environment Variables

### Required

| Variable | Direction | Consumer | Description |
|---|---|---|---|
| `DB_CONNECTION_STRING` | RW | `request_videos`, `download_videos` | PostgreSQL DSN with write access to `vision.video_artifacts`. Injected via Secret Manager CSI. |
| `DB_RO_CONNECTION_STRING` | RO | `request_videos`, `download_videos` | PostgreSQL DSN with read-only access to `hh_core` tables. |
| `VIDEO_BUCKET` | — | `download_videos` | GCS bucket name for video storage (e.g. `hh-vision-videos-live`). Required at startup; `download_videos` exits 1 if absent. |
| `ENVIRONMENT` | — | Both | Deployment tier: `development`, `release-candidate`, `staging`, `preview`, or `live`. Drives Secret Manager key prefixes. Default: `development`. |

### Optional / Developer-Only

| Variable | Consumer | Description |
|---|---|---|
| `LOCAL_RUNTIME` | Both | When set, enables file-based logging. Not injected in production. |
| `VEHICLE_ID` | `request_videos` | Override to process a single vehicle instead of the full fleet. |
| `GEOTAB_SOLUTION_ID` | `request_videos` | GeoTab SolutionId GUID that namespaces Add[MediaFile] records. Optional. |

### Prohibited Pattern

Scripts **must not** read provider API keys directly from environment variables. API keys and credentials are stored in Google Cloud Secret Manager and fetched at runtime via `get_api_token()`.

---

## 2. External Network Endpoints

### 2.1 PostgreSQL

All DB calls are wrapped with the shared `retry_db` decorator (`src/db.py`).

| Connection | Access | Tables / Schemas |
|---|---|---|
| `DB_CONNECTION_STRING` (RW) | INSERT, UPDATE, SELECT | `vision.video_artifacts` |
| `DB_RO_CONNECTION_STRING` (RO) | SELECT only | `hh_core.route_daily_sequence`, `hh_core.hh_work_order`, `hh_core.hh_location`, `hh_core.hh_address`, `hh_core.driver_location`, `hh_core.hh_business` |

**Retry policy:** 5 attempts, exponential backoff (2 s – 10 s), on `OperationalError` and `DisconnectionError`.

### 2.2 Google Cloud Storage

Accessed exclusively through `src/gcs.py`.

| Operation | Function |
|---|---|
| Upload | `upload_to_gcs(source_file_path, destination_blob_name)` |
| Download | `download_from_gcs(source_blob_name, destination_file_path)` |
| Copy | `copy_blob_in_gcs(source_blob_name, destination_blob_name)` |
| Preflight | `check_gcs_access()` → `"connected"` / `"bucket_not_found"` / `"error: ..."` |

**GCS path convention:**
```
{work_order_id}/{epoch_start}.mp4      # versioned copy
{work_order_id}/video.mp4              # canonical copy
```

### 2.3 Fleet Provider APIs

All provider modules live under `src/providers/`. Shared datetime utilities are in `src/providers/_utils.py`.

#### Samsara (`src/providers/samsara.py`)

**Base URL:** `https://api.samsara.com`  
**Auth:** `Authorization: Bearer {token}`

| Endpoint | Method | Purpose |
|---|---|---|
| `/cameras/media/retrieval` | POST | Request a video clip retrieval job |
| `/cameras/media/retrieval` | GET | Poll retrieval job status |
| `/cameras/media` | GET | Fetch media metadata |
| `/fleet/vehicles` | GET | List fleet vehicles (cursor-paginated) |
| `/fleet/vehicles/stats/history` | GET | Fetch GPS trajectory breadcrumbs |

#### Motive (`src/providers/motive.py`)

**Base URL:** `https://api.gomotive.com/v1`  
**Auth:** `X-Api-Key: {token}`

| Endpoint | Method | Purpose |
|---|---|---|
| `/video_recall_requests` | POST | Submit a video recall request |
| `/video_recall_requests/{recall_id}` | GET | Poll recall status |
| `/vehicles` | GET | List fleet vehicles (page-paginated) |
| `/vehicle_locations/{vehicle_id}` | GET | Fetch GPS location history (max 24 h) |

**Note:** 409 Conflict on `POST /video_recall_requests` means the same clip was already requested — treated as `"reused"`, not `"failed"`.

#### GeoTab (`src/providers/geotab.py`)

**Protocol:** MyGeotab JSON-RPC 2.0 via `POST /apiv1`  
**Server:** resolved per-business after `Authenticate` (may redirect from `my.geotab.com`)  
**Auth:** session credentials `{database, userName, sessionId}` — refreshed after 13 days

| RPC Method | Purpose |
|---|---|
| `Authenticate` | Start a session, returns credentials + server |
| `Get[Device]` | List fleet vehicles |
| `Add[MediaFile]` | Request async video retrieval (status `"Requested"`) |
| `Get[MediaFile]` | Poll retrieval status (`Requested → Processing → Ready`) |
| `DownloadMediaFile` | Authenticated video download |
| `Get[LogRecord]` | Fetch GPS trajectory breadcrumbs |

### 2.4 Google Cloud Secret Manager

**Secret naming convention:**

| Provider | Secret name pattern |
|---|---|
| Samsara | `{ENVIRONMENT}-samsara-api-key-{business_name}` |
| Motive | `{ENVIRONMENT}-motive-api-key-{business_name}` |
| GeoTab | `{ENVIRONMENT}-geotab-credentials-{business_name}` (JSON: `database`, `userName`, `password`) |

**Access pattern:** Read-only, `versions/latest` only. One call per `business_name` per process lifetime (cached in module-level `_API_TOKEN_CACHE` / `_SESSION_CACHE`).

**Provider detection:** `src/fleet_provider.get_provider(business_id)` probes Secret Manager in order (Samsara → Motive → GeoTab) to determine which provider is configured for a business. Result is cached in `_PROVIDER_CACHE` for the process lifetime.

---

## 3. Unified Provider Interface

### 3.1 FleetProvider ABC (`src/fleet_provider.py`)

All provider modules are wrapped by concrete classes that implement the `FleetProvider` abstract base class. Calling code must use `get_provider()` and never import provider modules directly.

```python
from src.fleet_provider import get_provider

provider = get_provider(business_id)  # resolves "samsara" | "motive" | "geotab"
```

### 3.2 Required methods — identical signature across all providers

```python
def get_fleet_vehicles(business_id: uuid.UUID) -> List[dict]:
    """
    Return all vehicles for the business.
    Each dict must contain at least 'id' (str) and 'name' (str).
    Returns [] on any failure.
    """

def request_video(
    vehicle_id: str,
    start_time: str,       # ISO 8601 UTC
    end_time: str,         # ISO 8601 UTC
    business_id: uuid.UUID,
    dry_run: bool = False,
) -> Tuple[Optional[str], Optional[str], int, str]:
    """
    Submit a video retrieval request.
    Returns: (retrieval_id, lowres_id, status_code, status_message)
    - retrieval_id: job ID on success, None on failure
    - lowres_id: low-res job ID if supported (Samsara only), None otherwise
    - status_code: HTTP/RPC status code
    - status_message: quota status or error string
    """

def get_retrieval_media(
    retrieval_id: str,
    business_id: uuid.UUID,
) -> Optional[List[Dict]]:
    """
    Poll retrieval status.
    Returns list of media items when ready, None if not yet ready or failed.
    """

def find_matching_video(
    media_items: Any,
    start_ref: datetime,
    end_ref: datetime,
    business_id: Optional[uuid.UUID] = None,
) -> Optional[Tuple]:
    """
    Select best matching video from media items.
    Returns (descriptor, available_at) or None.
    descriptor is passed directly to download_video().
    """

def download_video(descriptor: Any) -> Optional[str]:
    """
    Download video to a temp file.
    descriptor is whatever find_matching_video returned:
      - str URL for Samsara and Motive
      - dict {id, business_id} for GeoTab
    Returns local file path or None on failure.
    Caller is responsible for cleaning up the temp file and its parent directory.
    """

def download_descriptor_from_media_item(
    media_item: Dict,
    business_id: uuid.UUID,
) -> Any:
    """
    Extract the download descriptor from a raw media item returned by get_retrieval_media().
    The returned value is passed directly to download_video():
      - Samsara: URL string from media_item["urlInfo"]["url"]
      - Motive:  URL string from media_item["download_url"]
      - GeoTab:  dict {"id": ..., "business_id": ...} from media_item["_download_descriptor"]
    Returns None if the descriptor cannot be extracted.
    """

def get_trajectory(
    vehicle_id: str,
    business_id: uuid.UUID,
    start_time: datetime,
    end_time: datetime,
) -> pd.DataFrame:
    """
    Fetch GPS breadcrumbs for the vehicle in the given time window.
    Returns DataFrame with columns [timestamp, lat, lon, x, y].
    timestamp: Unix seconds (float)
    lat / lon: WGS84 decimal degrees
    x / y: UTM projected coordinates (meters)
    Returns empty DataFrame on any failure.
    """
```

### 3.3 Shared utilities (`src/providers/_utils.py`)

Do not duplicate these — import from `_utils`:

```python
from src.providers._utils import (
    parse_iso_datetime,    # ISO 8601 str → UTC-aware datetime
    format_iso_datetime,   # datetime → "YYYY-MM-DDTHH:MM:SSZ"
    datetime_to_iso_utc,   # datetime → ISO UTC string, rounded to second
    _resolve_business_name,# business_id → business_name str (raises on miss)
)
```

---

## 4. Success / Failure Surface

### 4.1 Exit Codes

| Code | Meaning |
|---|---|
| `0` | All work completed (possibly with per-item failures — check log for counts). |
| `1` | Fatal configuration or connectivity error; no work was attempted. |

### 4.2 Fatal Errors (exit 1)

| Script | Condition |
|---|---|
| `download_videos` | `VIDEO_BUCKET` env var is absent |
| `download_videos` | `check_gcs_access()` returns anything other than `"connected"` |
| `download_videos` | `SessionArtifacts` is `None` (DB not configured) |
| `request_videos` | `DB_RO_CONNECTION_STRING` is absent |
| `request_videos` | No routes found for the requested service date |
| Both | No Secret Manager secret found for the business (unknown provider) |

### 4.3 Per-Item Failures (exit 0, increments counter)

| Condition | Effect |
|---|---|
| Provider API returns `None` or empty list | `cnt_failed += 1`, logged, processing continues |
| GCS upload returns `False` after all retries | `cnt_failed += 1`, artifact status set to `failed` |
| No trajectory data for a vehicle | `cnt_skipped += 1`, logged |
| Video already exists for this WO | `cnt_reused += 1`, existing artifact returned |

### 4.4 Log Summary Line

```
Batch complete ({N} route(s), {N} vehicle(s)):
  {N} videos requested, {N} reused, {N} skipped, {N} failed
  out of {N} work orders
```

### 4.5 HTTP Services

#### `request_videos` — `POST /trigger`

Endpoint is served by `src/request_videos_service.py`.

**Required request fields:** `business_id`, `service_date`, `time_range`  
**Optional fields:** `route_id`, `vehicle_id`, `dry_run`, `geofence_radius`

| HTTP Status | Meaning |
|---|---|
| `200` | Batch completed, zero failures |
| `207` | Batch completed, some items failed (`failed > 0`) |
| `400` | Missing required fields, or no routes found for the date |
| `500` | Unexpected internal error |

#### `download_videos` — Health only

Served by `src/download_videos_service.py`. This service has **no trigger endpoint** — it is invoked as a cron job (`python src/download_videos_service.py`) and runs `run_batch()` once then exits.

| Endpoint | Method | Response |
|---|---|---|
| `/health` | GET | `{"status": "UP"}` 200 |
| `/health/live` | GET | `{"status": "UP"}` 200 |
| `/health/ready` | GET | `{"status": "UP"}` 200 |

### 4.6 Artifact Status Lifecycle

```
requested → downloading → downloaded → scored
                       ↘
                         failed
```

| Status | Set by | Meaning |
|---|---|---|
| `requested` | `request_videos` | Provider retrieval job submitted |
| `downloading` | `download_videos` | Claimed by a download worker |
| `downloaded` | `download_videos` | File in GCS, scoring pending |
| `scored` | `download_videos` | `video.mp4` canonical pointer updated |
| `failed` | Either script | Terminal; will not be retried without manual intervention |

---

## 5. Retry Utilities

Do not duplicate retry logic. Import the shared decorators:

```python
from src.db import retry_db  # for DB operations
# GCS retry is already applied inside src/gcs.py — do not re-wrap
```

Standard retry parameters for any new network I/O:
```python
stop=stop_after_attempt(5)
wait=wait_exponential(multiplier=1, min=2, max=10)
```

HTTP timeout for all provider API calls: **30 seconds** (`HTTP_TIMEOUT = 30` in each provider module).

---

## 6. Provider Implementation Status

| Capability | Samsara | Motive | GeoTab |
|---|---|---|---|
| `get_fleet_vehicles()` | ✓ | ✓ | ✓ |
| `request_video()` | ✓ | ✓ | ✓ |
| `get_retrieval_media()` | ✓ | ✓ | ✓ |
| `find_matching_video()` | ✓ | ✓ | ✓ |
| `download_video()` | ✓ | ✓ | ✓ |
| `download_descriptor_from_media_item()` | ✓ | ✓ | ✓ |
| `get_trajectory()` | ✓ | ✓ | ✓ |
| Low-res video stream | ✓ | — | — |
| Session-based auth | — | — | ✓ |
