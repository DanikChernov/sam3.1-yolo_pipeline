# request-videos — Service Documentation

## Overview

`request-videos` is the first stage of the Vision Pipeline. It accepts a trigger (either an HTTP `POST /trigger` from GCP Cloud Scheduler or a CLI invocation) and, for every work order on a given route and date, determines whether a vehicle passed close enough to the service point, finds the exact service moment in GPS data, and submits a video retrieval job to the fleet provider (Samsara, Motive, or GeoTab). The outcome of each job is written as a `video_artifact` row with `status = "requested"` so the downstream `download-videos` service can pick it up.

---

## Position in the System

```
GCP Cloud Scheduler
  └── POST /trigger ──► request-videos (this service)
                              │
                              ├── READ  hh_core.* (RO DB) — routes, WOs, addresses, trajectories
                              ├── GET   Fleet Provider API — GPS breadcrumbs
                              ├── POST  Fleet Provider API — video retrieval request → retrieval_id
                              └── INSERT/UPDATE  vision.video_artifacts (RW DB)

vision.video_artifacts (status="requested")
  └── polled by ──► download-videos service
```

The service is deployed as a standalone Docker container (`Dockerfile.request-videos`) running Gunicorn on port 8080. It has **no public ingress** — only Cloud Scheduler and operator tooling call it.

---

## HTTP API

### `POST /trigger`

Trigger a batch video request run for a business, date, and time window.

**Request body** (`application/json`):

| Field | Type | Required | Description |
|---|---|---|---|
| `business_id` | UUID string | Yes | Hauler/business identifier. Drives provider selection and Secret Manager lookup. |
| `service_date` | `YYYY-MM-DD` | Yes | The date for which routes and work orders are queried. |
| `time_range` | `HH:MM-HH:MM` | Yes | UTC time window for trajectory and video requests (e.g. `"06:00-14:00"`). |
| `route_id` | UUID string | No | Restrict to a single route. Omit to process all routes for the day. |
| `vehicle_id` | string | No | Restrict to a single vehicle. Useful for targeted retries. |
| `dry_run` | boolean | No (default `false`) | Run the full algorithm but skip the actual provider API calls and DB writes. |
| `geofence_radius` | float (meters) | No (default `100`) | Radius around each WO address used to filter trajectory points. |

**Example:**

```json
{
  "business_id": "a1b2c3d4-...",
  "service_date": "2026-04-28",
  "time_range": "06:00-14:00",
  "route_id": "f9e8d7c6-...",
  "geofence_radius": 80
}
```

**Response body:**

```json
{
  "status": "ok",
  "routes": 3,
  "vehicles": 3,
  "work_orders": 127,
  "requested": 118,
  "reused": 4,
  "skipped": 3,
  "failed": 2
}
```

| HTTP Status | Condition |
|---|---|
| `200` | Batch complete, `failed == 0` |
| `207` | Batch complete, `failed > 0` (partial success) |
| `400` | Missing required fields, or `ValueError` from `run_batch` (e.g. no routes found) |
| `500` | Unexpected internal error |

---

### `GET /health` · `GET /health/live` · `GET /health/ready`

Returns `{"status": "UP"}` with HTTP 200. Used as liveness and readiness probes. The service does not perform deep dependency checks on these endpoints — if the process is up, it responds.

---

## Core Algorithm (`scripts/request_videos.py :: run_batch`)

`run_batch` orchestrates the full pipeline for one trigger invocation.

```
run_batch(business_id, service_date, time_range, route_id?, vehicle_id?, dry_run, geofence_radius)
    │
    ├── 1. Resolve routes
    │       SELECT route_daily_sequence WHERE service_date = $date [AND route_id = $route_id]
    │
    ├── 2. For each route → resolve vehicle
    │       Fetch fleet vehicles from provider; match by route assignment
    │
    ├── 3. Fetch GPS trajectory
    │       provider.get_trajectory(vehicle_id, start_time, end_time)
    │       → DataFrame[timestamp, lat, lon, x, y]  (UTM-projected meters)
    │
    ├── 4. For each work order on the route
    │   │
    │   ├── 4a. Geofence filter
    │   │       haversine_distance(WO coords, traj point) ≤ geofence_radius
    │   │
    │   ├── 4b. Segment passes
    │   │       Split filtered points into passes by time gap > PASS_GAP_SECONDS (1200 s)
    │   │
    │   └── 4c. For each pass
    │       │
    │       ├── Expand trajectory horizon
    │       │       Extend snippet ±TRAJECTORY_HORIZON_METERS (75 m) around closest point
    │       │
    │       ├── DBSCAN stop detection
    │       │       detect_stops_dbscan(snippet, eps=10 m, min_samples=2, temporal_weight=0.001)
    │       │       → service_point = detected stop centroid  OR  closest GPS point (fallback)
    │       │
    │       ├── Compute video window
    │       │       start = service_point_time − PREROLL  (10 s)
    │       │       end   = service_point_time + POSTROLL (47 s)
    │       │
    │       ├── Deduplication check
    │       │       check_video_artifact_exists(vehicle_id, start, end, service_date)
    │       │       → if exists: cnt_reused++, skip
    │       │
    │       ├── Create artifact (status = "processing")
    │       │       INSERT vision.video_artifacts
    │       │
    │       ├── Request video
    │       │       provider.request_video(vehicle_id, start, end, business_id, dry_run)
    │       │       → (retrieval_id, lowres_retrieval_id, status_code, status_message)
    │       │
    │       └── Update artifact
    │               UPDATE vision.video_artifacts
    │               SET status = "requested", metadata_json.retrieval_id = ...
    │
    └── Return counters: routes, vehicles, work_orders, requested, reused, skipped, failed
```

### Key Tuning Constants

| Constant | Default | Purpose |
|---|---|---|
| `GEOFENCE_RADIUS_METERS` | 100 m | Initial filter radius around WO address |
| `TRAJECTORY_HORIZON_METERS` | 75 m | Trajectory snippet expansion on each side of closest point |
| `PASS_GAP_SECONDS` | 1200 s | Time gap that separates two distinct passes at the same WO |
| `PREROLL` | 10 s | Video start offset before service point |
| `POSTROLL` | 47 s | Video end offset after service point (57 s total clip) |
| `DBSCAN_EPS_METERS` | 10.0 m | DBSCAN neighbourhood radius |
| `DBSCAN_MIN_SAMPLES` | 2 | Minimum points to form a stop cluster |
| `DBSCAN_TEMPORAL_WEIGHT` | 0.001 | Weight of time dimension in DBSCAN distance |

---

## Database Interactions

### Read-Only (`DB_RO_CONNECTION_STRING` → `hh_core` schema)

| Table | Query |
|---|---|
| `hh_core.route_daily_sequence` | Resolve routes for service date |
| `hh_core.hh_work_order` | Fetch work orders per route |
| `hh_core.hh_address` | Geo-coordinates (EWKB) of each WO service address |
| `hh_core.hh_business` | Fleet provider type for the business |
| `hh_core.driver_location` | Legacy GPS breadcrumbs (used when provider trajectory unavailable) |

### Read-Write (`DB_CONNECTION_STRING` → `vision` schema)

| Operation | When |
|---|---|
| `INSERT video_artifacts` (status=`processing`) | Before provider API call |
| `UPDATE video_artifacts` (status=`requested`, metadata with `retrieval_id`) | After successful provider call |
| `UPDATE video_artifacts` (status=`failed`, `error_message`) | On provider call failure |
| `SELECT` for deduplication | Before each artifact insert |

### Retry Policy

All DB operations wrapped with `retry_db`: 5 attempts, exponential backoff 2 s – 10 s, on `OperationalError` / `DisconnectionError`.

---

## Fleet Provider Integration

The service is provider-agnostic. Provider selection is automatic:

```python
from src.fleet_provider import get_provider
provider = get_provider(business_id)  # probes Secret Manager: Samsara → Motive → GeoTab
```

Provider API keys are fetched from GCP Secret Manager at runtime (never from env vars) and cached in-process:

| Provider | Secret pattern |
|---|---|
| Samsara | `{ENVIRONMENT}-samsara-api-key-{business_name}` |
| Motive | `{ENVIRONMENT}-motive-api-key-{business_name}` |
| GeoTab | `{ENVIRONMENT}-geotab-credentials-{business_name}` (JSON) |

The two provider calls made by this service per work order pass:

1. **`provider.get_trajectory(vehicle_id, start, end)`** — GPS breadcrumbs as a DataFrame.
2. **`provider.request_video(vehicle_id, start, end, business_id)`** — Submits retrieval job, returns `retrieval_id`.

See [interface-contract.md](interface-contract.md) for the full `FleetProvider` ABC and per-provider endpoint details.

---

## Artifact Status Written by This Service

This service writes only two statuses:

| Status | Meaning |
|---|---|
| `processing` | Artifact row created; provider call in flight |
| `requested` | Provider accepted the job; `retrieval_id` stored in `metadata_json` |
| `failed` | Provider rejected the request (terminal; will not be retried automatically) |

Subsequent statuses (`downloading`, `downloaded`, `completed`, `timed-out`) are owned by `download-videos`. See [download-videos-service.md](download-videos-service.md) for the full downstream lifecycle.

---

## Configuration

### Required Environment Variables

| Variable | Description |
|---|---|
| `DB_CONNECTION_STRING` | PostgreSQL DSN with write access to `vision.video_artifacts` |
| `DB_RO_CONNECTION_STRING` | PostgreSQL DSN with read-only access to `hh_core` tables |

The service exits with code 1 at startup if either is absent.

### Optional Environment Variables

| Variable | Default | Description |
|---|---|---|
| `ENVIRONMENT` | `development` | Deployment tier; drives Secret Manager key prefixes |
| `LOCAL_RUNTIME` | unset | When set, enables file-based debug logging to `logs/` |
| `VEHICLE_ID` | unset | Restrict batch to a single vehicle ID |
| `GEOTAB_SOLUTION_ID` | unset | GeoTab SolutionId GUID for `Add[MediaFile]` namespacing |
| `PORT` | `8080` | HTTP listener port |

### Not Configurable via Env

Provider API keys are never read from environment variables. They are fetched from GCP Secret Manager via `get_api_token()` and cached for the process lifetime.

---

## Deployment

### Container

Built from `Dockerfile.request-videos`:

```
base:  python:3.10-slim
deps:  requirements-service.txt
cmd:   gunicorn --bind 0.0.0.0:8080 --workers 2 --timeout 300
               src.request_videos_service:app
```

Worker count is 2; timeout is 300 s to accommodate long batch runs.

### Health Probes

```yaml
livenessProbe:
  httpGet: { path: /health/live, port: 8080 }
readinessProbe:
  httpGet: { path: /health/ready, port: 8080 }
```

### Invocation (Cloud Scheduler)

```
POST /trigger
Content-Type: application/json

{
  "business_id": "...",
  "service_date": "YYYY-MM-DD",
  "time_range": "HH:MM-HH:MM"
}
```

Cloud Scheduler sends this on cron; the service processes the batch synchronously and returns the counters in the HTTP response.

---

## Observability

### Logging

- Production: Google Cloud Logging (structured JSON via `google-cloud-logging`)
- Local / `LOCAL_RUNTIME=true`: file handler writing to `logs/request_videos_{epoch}.log`
- Console handler always active at `WARNING` level

### Prometheus Metrics

Emitted by `src/metrics.py`:

| Metric | Type | Labels | Description |
|---|---|---|---|
| `vision_video_batch_requests_total` | Counter | `outcome` (requested, reused, skipped, failed) | Per-outcome counts per run |
| `samsara_api_requests_total` | Counter | `endpoint`, `method`, `status_code` | Provider API call results |
| `samsara_api_rate_limits_total` | Counter | `endpoint` | 429 responses from provider |
| `samsara_api_request_duration_seconds` | Histogram | — | Provider API latency |
| `vision_latency_seconds` | Histogram | `operation` | Internal stage latency (trajectory fetch, DB ops) |

### Batch Summary Log Line

Each run emits a structured summary:

```
Batch complete (N route(s), N vehicle(s)):
  N videos requested, N reused, N skipped, N failed
  out of N work orders
```

---

## Error Handling

| Scenario | Behaviour |
|---|---|
| Missing required JSON fields | HTTP 400, no processing |
| No routes found for date | `ValueError` → HTTP 400 |
| No trajectory data for vehicle | `cnt_skipped++`, processing continues |
| Provider API failure (non-fatal) | `cnt_failed++`, artifact marked `failed`, processing continues |
| Any `failed > 0` | HTTP 207 (partial success) |
| Unhandled exception | HTTP 500, logged with traceback |

---

## Related Documents

- [download-videos-service.md](download-videos-service.md) — Downstream service that consumes `status="requested"` artifacts, polls the provider, downloads and overlays videos, and writes the canonical `video.mp4`
- [interface-contract.md](interface-contract.md) — Full FleetProvider ABC, provider endpoints, DB tables, retry utilities
- [architecture.md](../architecture.md) — System-level architecture and Pub/Sub pipeline
