# Data Models — Documentation

## Overview

`src/data_models.py` defines all data structures used across the Vision Pipeline:

- **SQLAlchemy ORM models** — map to PostgreSQL tables; used by `src/db.py` for all database operations.
- **Pydantic validation models** — validate and parse incoming Pub/Sub message payloads in `src/pubsub.py`.

---

## SQLAlchemy ORM Models

### `VideoArtifact` — `vision.video_artifacts`

Tracks every video retrieval job from creation through to the final canonical `video.mp4`.

```python
class VideoArtifact(Base):
    __tablename__ = "video_artifacts"
    __table_args__ = {"schema": "vision"}
```

| Column | SQLAlchemy Type | Nullable | Description |
|---|---|---|---|
| `id` | `UUID` (PK) | No | Auto-generated row identifier (`uuid4`) |
| `work_order_id` | `UUID` | No | Work order this artifact belongs to (indexed) |
| `business_id` | `UUID` | No | Hauler/business identifier (indexed) |
| `route_id` | `UUID` | No | Route the work order was serviced on (indexed) |
| `account_id` | `UUID` | No | Account identifier |
| `service_date` | `Date` | No | Date the work order was serviced (indexed) |
| `file_path` | `String` | No | GCS path to the video file |
| `status` | `String` | — | Artifact lifecycle state (default `"pending"`) |
| `duration_seconds` | `Numeric` | Yes | Video duration in seconds (set after download) |
| `file_size_bytes` | `BigInteger` | Yes | File size in bytes (set after download) |
| `metadata_json` | `JSONB` | Yes | Provider-specific metadata (see below) |
| `created_at` | `DateTime` | — | Row creation timestamp (default `utcnow`) |
| `updated_at` | `DateTime` | — | Last update timestamp (auto-updated on change) |
| `error_message` | `Text` | Yes | Error details, set only when `status = "failed"` |

**Artifact Status Lifecycle:**

```
processing ──► requested ──► downloading ──► downloaded ──► completed
     │              │               │               │
     └──► failed    └──► failed     └──► failed  timed-out
```

| Status | Set by | Meaning |
|---|---|---|
| `processing` | `request_videos` | Row created; provider API call in flight |
| `requested` | `request_videos` | Provider accepted the job; `retrieval_id` in `metadata_json` |
| `downloading` | `download_videos` | Claimed by a worker (optimistic concurrency lock) |
| `downloaded` | `download_videos` | Per-camera file uploaded to GCS |
| `completed` | `download_videos` | Canonical `video.mp4` written; final state |
| `timed-out` | `download_videos` | Provider never delivered within `DOWNLOAD_TIMEOUT_DAYS` |
| `failed` | Either service | Terminal; requires manual intervention to retry |

**`metadata_json` common keys:**

| Key | Set by | Description |
|---|---|---|
| `retrieval_id` | `request_videos` | Provider retrieval job ID |
| `lowres_retrieval_id` | `request_videos` | Low-res stream ID (Samsara only) |
| `quality_score` | Both services | Video quality score — lower is better (see scoring table below) |
| `camera` | `download_videos` | Camera type (e.g. `dashcamRoadFacing`) |
| `available_at` | `download_videos` | ISO timestamp when the clip became available |
| `downloaded_at` | `download_videos` | ISO timestamp of successful download |
| `source_artifact` | `download_videos` | Source artifact `id` for `completed` canonical rows |
| `inputs` | `download_videos` | List of per-camera GCS paths that fed into `video.mp4` |

**Quality score values:**

| Score | Condition |
|---|---|
| 1 | Stop detected + container in view during service *(future, requires CV)* |
| 2 | Stop detected + container visible but far *(future, requires CV)* |
| **3** | **Stop detected, no container info** *(current best)* |
| 4 | No stop + container passed *(future, requires CV)* |
| **5** | **No stop, no container** *(current default)* |

A continuous distance penalty is added when available: `score = base_score + distance_meters × 0.01`.

---

### `DriverLocation` — `hh_core.driver_location`

Read-only GPS breadcrumbs. Queried by `get_driver_locations()` to reconstruct vehicle trajectories.

```python
class DriverLocation(Base):
    __tablename__ = "driver_location"
    __table_args__ = {"schema": "hh_core"}
```

| Column | SQLAlchemy Type | Nullable | Description |
|---|---|---|---|
| `id` | `UUID` (PK) | No | Row identifier |
| `business_id` | `UUID` | No | Hauler/business identifier (indexed) |
| `route_id` | `UUID` | No | Route identifier (indexed) |
| `service_date` | `Date` | No | Date of the service (indexed) |
| `geo_location` | `String` | No | PostGIS EWKB/EWKT point — parsed by `src/geo_utils.py` |
| `location_timestamp` | `Integer` | No | Unix timestamp in **milliseconds** (indexed) |

> `geo_location` is stored as a raw EWKB/EWKT string from PostGIS. Use `geo_utils.parse_ewkb_point()` to extract `(lat, lon)` coordinates.

---

## Pydantic Validation Models

Used in `src/pubsub.py` to validate incoming Pub/Sub message JSON before processing.

### `WorkOrderEvent`

Top-level event payload for a work order status change.

```python
class WorkOrderEvent(BaseModel):
    event_type: str = Field(..., regex=r"^work_order\.serviced$")
    ...
```

| Field | Type | Constraint | Description |
|---|---|---|---|
| `event_type` | `str` | `"work_order.serviced"` | Must be exactly this value |
| `work_order_id` | `UUID` | — | Work order identifier |
| `business_id` | `UUID` | — | Hauler/business identifier |
| `route_id` | `UUID` | — | Route identifier |
| `account_id` | `UUID` | — | Account identifier |
| `service_date` | `date` | — | Date of service (`YYYY-MM-DD`) |
| `location_lat` | `float` | — | WGS84 latitude of the service address |
| `location_long` | `float` | — | WGS84 longitude of the service address |
| `container` | `List[ContainerInfo]` | — | Container(s) associated with the work order |
| `file_path` | `str` | — | Initial GCS destination path |
| `timestamp` | `datetime` | — | Event creation timestamp |
| `metadata` | `Dict[str, Any]` | default `{}` | Optional extra fields passed through to `metadata_json` |

### `ContainerInfo`

Nested model within `WorkOrderEvent.container`.

| Field | Type | Description |
|---|---|---|
| `container_id` | `UUID` | Container identifier |
| `container_location_lat` | `float` | WGS84 latitude of the container |
| `container_location_long` | `float` | WGS84 longitude of the container |

---

## Dependencies

| Import | Used for |
|---|---|
| `sqlalchemy` | ORM column types, `declarative_base` |
| `sqlalchemy.dialects.postgresql` | `UUID`, `JSONB` PostgreSQL-specific types |
| `pydantic` | `BaseModel`, `Field` for input validation |
| `uuid` | Default value generation for UUID primary keys |

---

## Related Documents

- [db.md](db.md) — Functions that read and write these models
- [interface-contract.md](interface-contract.md) — DB schema context and environment variables
- [request-videos-service.md](request-videos-service.md) — Creates `VideoArtifact` rows (`processing → requested`)
- [download-videos-service.md](download-videos-service.md) — Updates `VideoArtifact` rows (`requested → completed`)
