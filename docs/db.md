# Database Layer — Documentation

## Overview

`src/db.py` is the sole database access layer for the Vision Pipeline. It exposes typed functions for reading GPS trajectory breadcrumbs and managing `video_artifact` lifecycle state. All operations use SQLAlchemy ORM sessions and are wrapped with a shared retry decorator.

`src/data_models.py` defines the SQLAlchemy ORM models and Pydantic input-validation models used throughout the service.

---

## Position in the System

```
Pub/Sub message
  └──► pubsub.py
           │
           ├── check_video_artifact_exists()   ──► vision.video_artifacts (RW)
           ├── create_video_artifact()          ──► vision.video_artifacts (RW)
           ├── get_driver_locations()           ──► hh_core.driver_location  (RO)
           ├── update_video_artifact_metadata() ──► vision.video_artifacts (RW)
           └── set_video_artifact_status()      ──► vision.video_artifacts (RW)

request_videos / download_videos scripts
           │
           ├── get_business_name()             ──► hh_core.hh_business (RO)
           ├── get_fleet_provider()            ──► hh_core.hh_business (RO)
           └── get_pending_video_artifacts()   ──► vision.video_artifacts (RW)
```

---

## Data Models (`src/data_models.py`)

### SQLAlchemy ORM Models

#### `VideoArtifact` — `vision.video_artifacts`

Primary storage for video retrieval jobs and their outcomes.

| Column | Type | Description |
|---|---|---|
| `id` | `UUID` (PK) | Auto-generated row identifier |
| `work_order_id` | `UUID` | Work order this artifact belongs to |
| `business_id` | `UUID` | Hauler/business identifier |
| `route_id` | `UUID` | Route the work order was serviced on |
| `account_id` | `UUID` | Account identifier |
| `service_date` | `Date` | Date the work order was serviced |
| `file_path` | `String` | GCS path to the video file |
| `status` | `String` | Artifact lifecycle state (see below) |
| `duration_seconds` | `Numeric` | Video duration (set after download) |
| `file_size_bytes` | `BigInteger` | File size in bytes (set after download) |
| `metadata_json` | `JSONB` | Provider-specific metadata (retrieval IDs, quality score, timestamps) |
| `created_at` | `DateTime` | Row creation timestamp |
| `updated_at` | `DateTime` | Last update timestamp (auto-updated) |
| `error_message` | `Text` | Terminal error details when `status = "failed"` |

**Artifact Status Lifecycle:**

```
processing ──► requested ──► downloading ──► downloaded ──► completed
     │              │               │
     └──► failed    └──► failed     └──► failed
                                    │
                               timed-out
```

| Status | Set by | Meaning |
|---|---|---|
| `processing` | `request_videos` | Artifact row created; provider call in flight |
| `requested` | `request_videos` | Provider accepted the job; `retrieval_id` stored in `metadata_json` |
| `downloading` | `download_videos` | Claimed by a download worker (concurrency lock) |
| `downloaded` | `download_videos` | File in GCS, per-camera path written |
| `completed` | `download_videos` | Canonical `video.mp4` written; final state |
| `timed-out` | `download_videos` | Provider never delivered within `DOWNLOAD_TIMEOUT_DAYS` |
| `failed` | Either service | Terminal; will not be retried without manual intervention |

---

#### `DriverLocation` — `hh_core.driver_location`

Read-only GPS breadcrumbs used to match vehicle trajectories to work order locations.

| Column | Type | Description |
|---|---|---|
| `id` | `UUID` (PK) | Row identifier |
| `business_id` | `UUID` | Hauler/business identifier |
| `route_id` | `UUID` | Route identifier |
| `service_date` | `Date` | Date of the service |
| `geo_location` | `String` | PostGIS EWKB/EWKT point (parsed by `geo_utils.py`) |
| `location_timestamp` | `Integer` | Unix timestamp in **milliseconds** |

---

### Pydantic Validation Models

#### `WorkOrderEvent`

Input validation model for Pub/Sub message payloads.

| Field | Type | Constraint |
|---|---|---|
| `event_type` | `str` | Must match `"work_order.serviced"` |
| `work_order_id` | `UUID` | — |
| `business_id` | `UUID` | — |
| `route_id` | `UUID` | — |
| `account_id` | `UUID` | — |
| `service_date` | `date` | — |
| `location_lat` | `float` | WGS84 latitude |
| `location_long` | `float` | WGS84 longitude |
| `container` | `List[ContainerInfo]` | Container(s) on this work order |
| `file_path` | `str` | Initial GCS destination path |
| `timestamp` | `datetime` | Event timestamp |
| `metadata` | `Dict[str, Any]` | Optional extra fields (default `{}`) |

#### `ContainerInfo`

Nested model within `WorkOrderEvent`.

| Field | Type |
|---|---|
| `container_id` | `UUID` |
| `container_location_lat` | `float` |
| `container_location_long` | `float` |

---

## Database Connections (`src/db.py`)

Two separate SQLAlchemy engines are initialised at module import time. Both are `None` if the corresponding environment variable is absent — all functions check for this and return safely without raising.

| Engine | Env var | Schema access | Session factory |
|---|---|---|---|
| `engine_artifacts` | `DB_CONNECTION_STRING` | `vision` (RW) | `SessionArtifacts` |
| `engine_trajectory` | `DB_RO_CONNECTION_STRING` | `hh_core` (RO) | `SessionTrajectory` |

---

## Retry Strategy

All public functions are decorated with `@retry_db`:

```python
retry_db = retry(
    stop=stop_after_attempt(5),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    retry=retry_if_exception_type((OperationalError, DisconnectionError)),
    before_sleep=before_sleep_log(logger, logging.WARNING),
)
```

| Parameter | Value |
|---|---|
| Max attempts | 5 |
| Backoff | Exponential, 2 s – 10 s |
| Retriable exceptions | `OperationalError`, `DisconnectionError` |
| Non-retriable exceptions | All others (re-raised immediately) |

Do not wrap calls to these functions with additional retry logic — the decorator already handles transient failures.

---

## Function Reference

### Read-Only (RO DB — `hh_core`)

---

#### `get_driver_locations`

```python
def get_driver_locations(
    business_id: uuid.UUID,
    route_id: uuid.UUID,
    service_date: str,          # "YYYY-MM-DD"
    min_timestamp: datetime,    # UTC-aware
    max_timestamp: datetime,    # UTC-aware
) -> List[Dict[str, Any]]
```

Returns GPS breadcrumbs for a vehicle on a given route and date within a time window.

- Timestamps are internally converted to **milliseconds** before querying.
- Sets `app.current_business_id` PostgreSQL config before querying (Row Level Security).
- Returns `[]` if RO DB is not configured or on query error (after retries are exhausted).

**Return shape:**
```python
[
    {"geo_location": "<PostGIS EWKB string>", "location_timestamp": <int ms>},
    ...
]
```

**Metrics:** records `db_driver_locations` latency via `src/metrics.latency()`.

---

#### `get_business_name`

```python
def get_business_name(business_id: uuid.UUID) -> str | None
```

Looks up `business_name` from `hh_core.hh_business` by `rowid`. Returns `None` if not found or RO DB is unavailable.

---

#### `get_fleet_provider`

```python
def get_fleet_provider(business_id: uuid.UUID) -> str | None
```

Looks up `fleet_provider` from `hh_core.hh_business` by `rowid`. Returns `None` if not found or RO DB is unavailable.

---

### Read-Write (RW DB — `vision`)

---

#### `check_video_artifact_exists`

```python
def check_video_artifact_exists(work_order_id: uuid.UUID) -> uuid.UUID | None
```

Idempotency check. Returns the `id` of an existing artifact for the work order, or `None` if none exists. Called before creating a new artifact to prevent duplicates.

---

#### `create_video_artifact`

```python
def create_video_artifact(message_data: dict) -> uuid.UUID | None
```

Inserts a new `VideoArtifact` row with `status = "processing"`.

**Required keys in `message_data`:**

| Key | Type |
|---|---|
| `work_order_id` | `UUID` |
| `business_id` | `UUID` |
| `route_id` | `UUID` |
| `account_id` | `UUID` |
| `service_date` | `date` |
| `file_path` | `str` |
| `metadata` | `dict` (optional, defaults to `{}`) |

Returns the new row's `id`, or `None` if the DB is not configured. Rolls back and re-raises on error.

---

#### `set_video_artifact_status`

```python
def set_video_artifact_status(
    row_id: uuid.UUID,
    status: str,
    error_message: str = None,
)
```

Updates only the `status` field. If `status == "failed"` and `error_message` is provided, also sets `error_message`.

---

#### `set_video_artifact_file_path`

```python
def set_video_artifact_file_path(row_id: uuid.UUID, file_path: str)
```

Replaces the `file_path` field. Used after the GCS upload path is finalised.

---

#### `prepend_video_artifact_file_path`

```python
def prepend_video_artifact_file_path(work_order_id: uuid.UUID, prefix: str)
```

Prepends `prefix` to the existing `file_path` for the artifact matching `work_order_id`. Used to add a GCS bucket prefix after the path is initially written.

---

#### `update_video_artifact_metadata`

```python
def update_video_artifact_metadata(
    row_id: uuid.UUID,
    status: str,
    metadata_json: Dict[str, Any] = None,
    error_message: str = None,
    file_path: str = None,
)
```

Primary update function used after provider interactions. Merges `metadata_json` into the existing JSONB field (uses `flag_modified` to signal SQLAlchemy of the in-place dict update). Sets `status`, optionally `file_path`, and optionally `error_message`.

**`metadata_json` common keys (provider-populated):**

| Key | Set by | Description |
|---|---|---|
| `retrieval_id` | `request_videos` | Provider retrieval job ID |
| `lowres_retrieval_id` | `request_videos` | Low-res stream ID (Samsara only) |
| `quality_score` | `request_videos` / `download_videos` | Video quality score (lower = better) |
| `camera` | `download_videos` | Camera type (`dashcamRoadFacing`, etc.) |
| `available_at` | `download_videos` | ISO timestamp when clip became available |
| `downloaded_at` | `download_videos` | ISO timestamp of download completion |
| `source_artifact` | `download_videos` | Source artifact ID for `completed` canonical artifacts |
| `inputs` | `download_videos` | List of per-camera source paths |

---

#### `get_pending_video_artifacts`

```python
def get_pending_video_artifacts(days: int = 3, limit: int = 50) -> List[VideoArtifact]
```

Returns up to `limit` artifacts with `status = "requested"` created within the last `days` days.

Results are ordered by `random()` so that concurrent workers are less likely to grab the same batch and repeated runs do not latch onto the same stuck artifacts.

Returns `[]` if RW DB is not configured or `days <= 0`.

---

## Configuration

| Environment Variable | Required | Description |
|---|---|---|
| `DB_CONNECTION_STRING` | Yes (for writes) | PostgreSQL DSN with write access to `vision.video_artifacts` |
| `DB_RO_CONNECTION_STRING` | Yes (for reads) | PostgreSQL DSN with read-only access to `hh_core` tables |

Both engines initialise at module import. If a variable is absent, the corresponding `Session*` factory is `None` and all functions that depend on it return early without error.

---

## Error Handling

| Scenario | Behaviour |
|---|---|
| `DB_CONNECTION_STRING` not set | `SessionArtifacts = None`; all RW functions log an error and return `None` / `[]` |
| `DB_RO_CONNECTION_STRING` not set | `SessionTrajectory = None`; all RO functions log an error and return `None` / `[]` |
| `OperationalError` / `DisconnectionError` | Retried up to 5 times with exponential backoff |
| Any other exception | Rolled back (for RW), re-raised immediately (no retry) |
| Row not found on update | Logged as `WARNING`; no error raised |

---

## Related Documents

- [interface-contract.md](interface-contract.md) — DB schema context, retry policy, environment variables
- [request-videos-service.md](request-videos-service.md) — Upstream consumer: inserts and transitions `processing → requested`
- [download-videos-service.md](download-videos-service.md) — Downstream consumer: transitions `requested → downloading → downloaded → completed`
