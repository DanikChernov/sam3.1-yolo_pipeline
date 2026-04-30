# Observability — Documentation

## Overview

Two modules handle observability for the Vision Pipeline:

- **`src/metrics.py`** — defines all Prometheus metrics and exposes typed helper functions for recording them.
- **`src/health_check.py`** — performs deep dependency checks (DB, GCS, Pub/Sub, env vars) and updates the health gauges in `metrics.py`. Called by the `/health` Flask route in `main.py`.

---

## `src/metrics.py`

### Metric Definitions

#### Samsara API Metrics

| Metric name | Type | Labels | Description |
|---|---|---|---|
| `samsara_api_requests_total` | Counter | `endpoint`, `method`, `status_code` | Every outbound Samsara API call |
| `samsara_api_rate_limits_total` | Counter | `endpoint` | Calls that received HTTP 429 |
| `samsara_api_request_duration_seconds` | Histogram | `endpoint` | Samsara API call latency |

Histogram buckets for `samsara_api_request_duration_seconds`: `[0.1, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0]` seconds.

#### Health Gauges

| Metric name | Type | Description |
|---|---|---|
| `vision_db_up` | Gauge | PostgreSQL RW connection — `1` = up, `0` = down |
| `vision_db_ro_up` | Gauge | PostgreSQL RO connection — `1` = up, `0` = down |
| `vision_gcs_up` | Gauge | GCS bucket connection — `1` = up, `0` = down |
| `vision_pubsub_up` | Gauge | Pub/Sub connection — `1` = up, `0` = down |

#### Vision Service Metrics

| Metric name | Type | Labels | Description |
|---|---|---|---|
| `vision_pubsub_messages_total` | Counter | `outcome` | Pub/Sub messages processed by the pipeline |
| `vision_video_downloads_total` | Counter | `status` | Per-artifact download + GCS upload outcomes |
| `vision_video_batch_requests_total` | Counter | `outcome` | Per-artifact outcomes from `request_videos` batch runs |
| `vision_latency_seconds` | Histogram | `operation` | Internal stage latencies |

**`vision_pubsub_messages_total` — `outcome` label values:**

| Value | Meaning |
|---|---|
| `processed` | Message handled successfully end-to-end |
| `failed` | Message processing raised an unhandled error |

**`vision_video_downloads_total` — `status` label values:**

| Value | Meaning |
|---|---|
| `success` | File downloaded and uploaded to GCS |
| `failed` | Download or GCS upload failed |

**`vision_video_batch_requests_total` — `outcome` label values:**

| Value | Meaning |
|---|---|
| `requested` | Provider accepted the retrieval job |
| `reused` | Existing artifact reused (deduplication) |
| `skipped` | No trajectory data for vehicle |
| `failed` | Provider rejected or errored |

**`vision_latency_seconds` — `operation` label values:**

| Value | Recorded by | Description |
|---|---|---|
| `artifact_processing` | `pubsub.py` | Full Pub/Sub message handling time |
| `db_driver_locations` | `db.py` | `get_driver_locations()` query time |
| `gcs_upload` | `gcs.py` | `upload_to_gcs()` transfer time |

Histogram buckets for `vision_latency_seconds`: `[0.1, 0.5, 1, 2, 5, 10, 30, 60, 120, 300]` seconds.

---

### Helper Functions

All callers should use these helpers rather than referencing metric objects directly.

#### `samsara_request`

```python
def samsara_request(endpoint: str, method: str, status_code: str, duration: float)
```

Records a single Samsara API call. Increments `samsara_api_requests_total`, observes `samsara_api_request_duration_seconds`, and additionally increments `samsara_api_rate_limits_total` when `status_code == "429"`.

---

#### `pubsub_message`

```python
def pubsub_message(outcome: str)
```

Increments `vision_pubsub_messages_total` with the given `outcome` label (`"processed"` or `"failed"`).

---

#### `video_downloaded`

```python
def video_downloaded(status: str)
```

Increments `vision_video_downloads_total` with `status` label (`"success"` or `"failed"`).

---

#### `video_batch_request`

```python
def video_batch_request(outcome: str)
```

Increments `vision_video_batch_requests_total` with `outcome` label (`"requested"`, `"reused"`, `"skipped"`, or `"failed"`).

---

#### `latency`

```python
def latency(operation: str, seconds: float)
```

Observes a duration in `vision_latency_seconds` for the given `operation` label.

---

#### `update_health`

```python
def update_health(db: bool, db_ro: bool, gcs: bool, pubsub: bool)
```

Sets all four health gauges atomically. Called at the end of every `perform_health_check()` invocation so that the gauges stay in sync with the latest probe results.

| Parameter | Gauge updated |
|---|---|
| `db` | `vision_db_up` |
| `db_ro` | `vision_db_ro_up` |
| `gcs` | `vision_gcs_up` |
| `pubsub` | `vision_pubsub_up` |

---

## `src/health_check.py`

### Required Environment Variables

`REQUIRED_ENV_VARS` is the authoritative list of environment variables the Vision Pipeline service needs at runtime:

```python
REQUIRED_ENV_VARS = [
    "VIDEO_BUCKET",
    "TOPIC_WO_STATUS_EVENTS",
    "TOPIC_WO_STATUS_EVENTS_DLQ",
    "SUBSCRIPTION_WO_STATUS_EVENTS",
    "SUBSCRIPTION_WO_STATUS_EVENTS_DLQ",
    "DB_CONNECTION_STRING",
    "DB_RO_CONNECTION_STRING",
]
```

### Functions

#### `validate_environment_variables`

```python
def validate_environment_variables() -> tuple[bool, list[str]]
```

Checks that every variable in `REQUIRED_ENV_VARS` is set and non-empty.

Returns `(True, [])` if all are present, or `(False, ["MISSING_VAR", ...])` listing the absent ones.

---

#### `perform_health_check`

```python
def perform_health_check() -> dict
```

Probes all four dependencies and returns a status dict. Called by the `/health` Flask route in `main.py` on every request.

**Probes performed:**

| Component | How checked |
|---|---|
| RW DB (`engine_artifacts`) | `SELECT 1` via SQLAlchemy connection |
| RO DB (`engine_trajectory`) | `SELECT 1` via SQLAlchemy connection |
| GCS | `gcs.check_gcs_access()` |
| Pub/Sub | Hardcoded `"connected"` *(probe temporarily disabled — see note below)* |
| Env vars | `validate_environment_variables()` |

> **Note:** Pub/Sub access check (`check_pubsub_access()`) is currently disabled to avoid polling the subscription outside of active processing mode. The gauge is set based on the hardcoded `"connected"` value until this is re-enabled.

**Return dict shape:**

```python
{
    "db_status":      "connected" | "not_configured" | "error: <message>",
    "db_ro_status":   "connected" | "not_configured" | "error: <message>",
    "gcs_status":     "connected" | "bucket_not_found" | "error: <message>",
    "pubsub_status":  "connected",
    "env_vars_status": "all_defined" | "missing: VAR1, VAR2",
    "status":         "UP" | "DOWN",
}
```

**`status` is `"DOWN"` if any of the following is true:**
- Any dependency status is not `"connected"`
- `env_vars_status` is not `"all_defined"`

After building the dict, calls `metrics.update_health()` to sync all four health gauges.

---

## Metrics Endpoint

Prometheus metrics are exposed at `GET /metrics` by the Flask app in `main.py` via `prometheus_client.generate_latest()`. This endpoint is scraped by the Prometheus instance defined in `monitoring/prometheus.yml`.

---

## Dependencies

| Library | Used in | Purpose |
|---|---|---|
| `prometheus_client` | `metrics.py` | `Counter`, `Histogram`, `Gauge` metric types |
| `sqlalchemy` | `health_check.py` | `text()` for `SELECT 1` probe |
| `src.db` | `health_check.py` | `engine_artifacts`, `engine_trajectory` engine references |
| `src.gcs` | `health_check.py` | `check_gcs_access()` |
| `src.pubsub` | `health_check.py` | `check_pubsub_access()` *(currently unused)* |
| `src.metrics` | `health_check.py` | `update_health()` |

---

## Related Documents

- [db.md](db.md) — `engine_artifacts` / `engine_trajectory` probed by `perform_health_check`
- [gcs.md](gcs.md) — `check_gcs_access()` called during health check
- [interface-contract.md](interface-contract.md) — Environment variable reference
