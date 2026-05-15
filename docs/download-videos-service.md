# download-videos — Service Documentation

## Overview

`download-videos` is the second and final stage of the Vision Pipeline. It is a polling worker — not an HTTP server — invoked on a cron schedule by GCP Cloud Scheduler. Each invocation claims a batch of `video_artifact` rows with `status = "requested"`, polls the fleet provider to check if the video clips are ready, downloads them, applies an ffmpeg timestamp overlay, and uploads the results to GCS. When every artifact for a work order has been resolved, the worker selects the lowest-cost video, re-encodes it with branding, and writes it as the canonical `video.mp4` for that work order.

---

## Position in the System

```
vision.video_artifacts (status="requested")
  └── polled by ──► download-videos (this service)
                          │
                          ├── SELECT + claim → status="downloading"  (RW DB)
                          ├── GET  media (retrieval_id)              (Samsara Retrieval API)
                          │       └── available / not_ready
                          ├── download → /tmp/                       (Samsara media URL)
                          ├── ffmpeg timestamp overlay               (local)
                          ├── PUT  videos/{biz}/{date}/{wo_id}/{epoch}_{camera}.mp4  (GCS)
                          ├── UPDATE status="downloaded"             (RW DB)
                          │
                          └── [when all WO artifacts done]
                                ├── SELECT best artifact (lowest quality_score)
                                ├── ffmpeg timestamp + "Hauler Hero" overlay
                                ├── PUT  videos/{biz}/{date}/{wo_id}/video.mp4  (GCS)
                                └── INSERT new artifact status="completed"      (RW DB)
```

The service has **no HTTP ingress**. Cloud Scheduler invokes it as a one-shot process via a cron trigger; the process runs to completion and exits.

---

## Invocation

### CLI (primary — triggered by Cloud Scheduler)

```bash
python -m scripts.download_videos [OPTIONS]
```

| Flag | Default | Description |
|---|---|---|
| `--dry-run` | false | Check availability but skip all downloads, uploads, and DB writes |
| `--work-order <uuid>` | all | Restrict to artifacts for a single work order |
| `--verbose` | false | Set log level to DEBUG; also writes `artifact_id.csv` |

### Cloud Scheduler (cron invocation)

```
Schedule:   <cron expression>
Target:     download-videos container
Command:    python -m scripts.download_videos
```

No HTTP payload is sent. The script reads all state from the database.

---

## Core Algorithm

Each invocation runs the following top-level flow:

```
main()
  │
  ├── Pre-flight
  │     ├── Verify VIDEO_BUCKET is set
  │     └── check_gcs_access() — exit 1 if bucket unreachable
  │
  ├── Fetch pending artifacts
  │     ├── SELECT video_artifacts WHERE status='requested'
  │     │     AND service_date >= today - DEFAULT_DAYS_CUTOFF (7 days)
  │     │     LIMIT DEFAULT_LIMIT (3000)
  │     ├── Bulk-claim: UPDATE status='downloading'  [concurrency lock]
  │     └── Fetch 'downloaded' siblings for the same WO IDs
  │           (needed for video selection Phase 2)
  │
  ├── Group artifacts by work_order_id
  │
  └── For each WO group → process_wo_group()
        ├── Phase 0: WO health check
        │     └── If already 'completed': skip entire group
        │
        ├── Phase 1: Download each claimed artifact
        │     └── For each artifact → process_artifact()
        │           ├── Reused artifact? → copy status from source artifact
        │           ├── Poll Samsara: GET /cameras/media/retrieval?id={retrieval_id}
        │           │     └── status != 'available' → return "unavailable"
        │           │                                 (revert to 'requested' for next run)
        │           ├── Filter media items by vehicle_id + status='available'
        │           ├── Sort: dashcamRoadFacing first
        │           ├── For each camera:
        │           │     ├── Download MP4 to /tmp/
        │           │     ├── _get_video_info() via ffprobe
        │           │     │     (duration_seconds, file_size_bytes)
        │           │     └── upload_to_gcs() →
        │           │           videos/{biz}/{date}/{wo_id}/{epoch}_{camera}.mp4
        │           └── UPDATE artifact: status='downloaded', metadata.camera,
        │                   metadata.quality_score, metadata.available_at,
        │                   metadata.downloaded_at, metadata.inputs
        │
        └── Phase 2: Video selection (runs only when all WO artifacts are resolved)
              ├── Count remaining 'requested'/'downloading' artifacts for this WO
              ├── Stale service date (> DOWNLOAD_TIMEOUT_DAYS=3 days)?
              │     └── Mark remaining artifacts as 'timed-out' and proceed
              ├── Still pending? → defer selection to next run
              └── All resolved → _select_and_copy_best_video()
                    ├── Find lowest quality_score across 'downloaded' artifacts
                    ├── Download best artifact from GCS to /tmp/
                    ├── _overlay_timestamp(): ffmpeg burns
                    │     - timestamp (local timezone, resolved via timezonefinder)
                    │     - "Hauler Hero" branding  (top-right, white + shadow)
                    │     - font size scales with video width: 50*w/1280
                    ├── upload_to_gcs() → videos/{biz}/{date}/{wo_id}/video.mp4
                    └── INSERT new artifact: status='completed',
                              metadata.source_artifact, metadata.quality_score
```

---

## Video Quality Score

Every downloaded artifact is assigned a `quality_score` (lower = better). The score drives both the `video.mp4` selection and future computer vision prioritisation.

| Score | Condition | Notes |
|---|---|---|
| 1 | Stop + container in view during service | Future (requires CV) |
| 2 | Stop + container visible but far | Future (requires CV) |
| **3** | **Stop detected, no container info** | Current best without CV |
| 4 | No stop + container passed | Future (requires CV) |
| **5** | **No stop, no container** | Current default when no stop detected |

A continuous distance penalty is added when the service-point-to-stop distance is available:

```
score = base_score + service_point_distance_meters * 0.01
```

A pre-computed `quality_score` in `metadata_json` (set by `request_videos`) takes precedence over inference.

When multiple artifacts exist for a WO, `dashcamRoadFacing` camera breaks ties at equal score.

---

## GCS Path Convention

| Path | Written by | Description |
|---|---|---|
| `videos/{biz}/{date}/{wo_id}/{epoch}_{camera}.mp4` | Phase 1 | Per-pass, per-camera versioned clip |
| `videos/{biz}/{date}/{wo_id}/video.mp4` | Phase 2 | Canonical, lowest-cost, timestamp-overlaid clip |

`video.mp4` is overwritten each time a better video is found on subsequent cron runs.

---

## ffmpeg Timestamp Overlay

Applied in `_select_and_copy_best_video()` before writing `video.mp4`. Disabled if `OVERLAY_TIMESTAMP = False`.

**What is rendered:**

| Element | Position | Style |
|---|---|---|
| Running wall-clock timestamp | Top-left (x=50, y=50) | White text + black shadow (+3,+3) |
| "Hauler Hero" branding | Top-right (right-aligned, y=50) | White text + black shadow |

**Font size** scales proportionally with the video width (`50*w/1280`), so the overlay looks consistent at 640p, 1080p, and 1920p.

**Timezone** is resolved from the WO's address GPS coordinates via `timezonefinder`. If the timezone cannot be determined, the overlay falls back to UTC with a " UTC" suffix label.

**ffmpeg command summary:**

```
ffmpeg -y -i <raw.mp4>
  -vf "drawtext=...(shadow)..., drawtext=...(white)...,
       drawtext=...(logo shadow)..., drawtext=...(logo white)..."
  -b:v 1500k -an <output.mp4>
```

- Audio is stripped (`-an`) — dashcam clips contain no useful audio.
- Timeout: 300 seconds. Falls back to the un-overlaid file on timeout or `ffmpeg` not found.

---

## Concurrency Protection

Multiple cron invocations can overlap. The claiming step prevents double-processing:

```sql
UPDATE vision.video_artifacts
SET    status = 'downloading'
WHERE  id IN (<batch_ids>)
AND    status = 'requested'   -- only claims rows still unclaimed
```

The `WHERE status = 'requested'` predicate acts as an optimistic lock. Any artifact already claimed by a concurrent process is silently skipped; the log emits a warning for the count mismatch.

---

## Timeout Handling

If a `service_date` is older than `DOWNLOAD_TIMEOUT_DAYS` (default: 3 days) and some artifacts are still `requested` or `downloading`, the worker:

1. Marks all remaining pending artifacts as `timed-out`.
2. Proceeds immediately to Phase 2 video selection using whatever `downloaded` artifacts exist.

This prevents a stale Samsara retrieval job from blocking the WO's canonical `video.mp4` indefinitely.

---

## Artifact Status Lifecycle (this service's portion)

```
requested ──(claimed)──► downloading
                              │
                    ┌─────────┴──────────┐
                 available           not_ready
                    │                    │
                 downloaded          requested   ← reverted for next run
                    │
         [all WO artifacts resolved]
                    │
                 completed  (new artifact row, points to video.mp4)
                    │
         [still pending after DOWNLOAD_TIMEOUT_DAYS]
                    │
                timed-out  (terminal, proceeds to selection anyway)
```

| Status | Set by | Meaning |
|---|---|---|
| `downloading` | This service (claim step) | In-flight; prevents parallel grab |
| `downloaded` | This service (Phase 1) | File in GCS, per-camera path |
| `completed` | This service (Phase 2) | `video.mp4` written; final state |
| `timed-out` | This service (timeout) | Provider never delivered; selection proceeds without it |
| `failed` | This service | Download or GCS upload failed; terminal |

---

## Database Interactions

### Read-Write (`DB_CONNECTION_STRING` → `vision` schema)

| Operation | When |
|---|---|
| Bulk UPDATE `requested` → `downloading` | Claim step at startup |
| SELECT artifacts by `work_order_id` + status | Group build, sibling fetch |
| UPDATE `downloading` → `downloaded` (+ metadata) | After successful GCS upload |
| UPDATE → `requested` | Provider returned not-ready; revert for next run |
| UPDATE → `failed` | Download or GCS error |
| UPDATE → `timed-out` | Service date past DOWNLOAD_TIMEOUT_DAYS |
| INSERT new artifact (`completed`) | Phase 2 video selection |
| SELECT `downloaded` artifacts for WO | Phase 2 best-score selection |

### Read-Only (`DB_RO_CONNECTION_STRING` → `hh_core` schema)

| Table | Query |
|---|---|
| `hh_core.hh_work_order` | Join path for timezone lookup |
| `hh_core.hh_location` | Join path for timezone lookup |
| `hh_core.hh_address` | `geo_location` (EWKB) → lat/lon → IANA timezone |

Timezone lookup is best-effort. On failure (no RO DB, missing address, or `timezonefinder` returns None), the overlay falls back to UTC without failing the artifact.

### Retry Policy

All DB operations use `retry_db`: 5 attempts, exponential backoff 2 s – 10 s, on `OperationalError` / `DisconnectionError`.

---

## Configuration

### Required Environment Variables

| Variable | Description |
|---|---|
| `DB_CONNECTION_STRING` | PostgreSQL DSN with write access to `vision.video_artifacts` |
| `VIDEO_BUCKET` | GCS bucket name (e.g. `midnight-ai-annotation-data-prod`). Process exits 1 if absent. |

### Optional Environment Variables

| Variable | Default | Description |
|---|---|---|
| `DB_RO_CONNECTION_STRING` | unset | Enables timezone lookup from `hh_core`. Without it, overlays fall back to UTC. |
| `ENVIRONMENT` | `development` | Deployment tier; drives Secret Manager key prefixes for provider API keys |
| `LOCAL_RUNTIME` | unset | Enables file-based debug logging to `logs/download_videos_{epoch}.log` |

### Key Code Constants

| Constant | Default | Purpose |
|---|---|---|
| `DEFAULT_DAYS_CUTOFF` | 7 | Only process artifacts with `service_date >= today - 7d` |
| `DEFAULT_LIMIT` | 3000 | Max artifacts per run (after grouping by WO) |
| `DOWNLOAD_TIMEOUT_DAYS` | 3 | Days before stale requested artifacts are timed out |
| `OVERLAY_TIMESTAMP` | `True` | Enable/disable ffmpeg timestamp branding |
| `POLL_INTERVAL` | `None` | Optional sleep (seconds) between artifact checks within a run |

---

## Deployment

### Container

Built from `Dockerfile` (the main PyTorch base image, which includes ffmpeg):

```
base:  us-docker.pkg.dev/.../pytorch-cu124.2-4.py310
deps:  requirements.txt  (includes timezonefinder, scikit-learn, tqdm, etc.)
cmd:   python -m scripts.download_videos
```

`ffmpeg` and `ffprobe` must be available in the container `PATH`. The PyTorch base image includes them.

### Health Check

```yaml
healthcheck:
  test: ["CMD", "python", "-c", "import src.db; print('ok')"]
```

The worker provides `GET /health` only via the companion `main.py` Flask app (legacy). The cron worker itself is not long-lived and does not expose an HTTP port.

### Invocation (Cloud Scheduler — cron)

```
Schedule:  <cron expression>
Target:    download-videos container
Command:   python -m scripts.download_videos
```

The process exits 0 on completion (even with per-item failures), 1 on fatal pre-flight failure.

---

## Observability

### Logging

- Production: Google Cloud Logging (structured JSON)
- Local / `LOCAL_RUNTIME=true`: file handler → `logs/download_videos_{epoch}.log`
- Console handler always active at `WARNING` level; `--verbose` promotes to `DEBUG`

### Prometheus Metrics (via `src/metrics.py`)

| Metric | Type | Labels | Description |
|---|---|---|---|
| `vision_video_downloads_total` | Counter | `status` (success, failed) | Per-artifact download outcome |
| `vision_latency_seconds` | Histogram | `operation` (artifact_processing, gcs_upload) | Stage latency |
| `vision_db_up` | Gauge | — | RW DB connectivity (0/1) |
| `vision_gcs_up` | Gauge | — | GCS bucket connectivity (0/1) |
| `samsara_api_requests_total` | Counter | `endpoint`, `method`, `status_code` | Provider API calls |
| `samsara_api_rate_limits_total` | Counter | `endpoint` | 429s from Samsara |
| `samsara_api_request_duration_seconds` | Histogram | — | Provider API latency |

### Run Summary Log Line

```
Download complete: N downloaded, N unavailable, N failed
  out of N artifacts across N work order(s)
```

---

## Error Handling

| Scenario | Behaviour |
|---|---|
| `VIDEO_BUCKET` not set | Exit 1 before any processing |
| GCS bucket unreachable | Exit 1 before any processing |
| `DB_CONNECTION_STRING` not set | `SessionArtifacts` is None; all DB ops are no-ops; artifacts are not claimed |
| Provider returns not-ready | `status` reverted to `requested`; retried on next cron run |
| Provider retrieval_id/vehicle_id missing | Artifact marked `failed` (terminal) |
| Download from provider URL fails | Artifact marked `failed` |
| GCS upload fails | Artifact marked `failed` |
| ffmpeg not found | Overlay skipped; raw video uploaded as-is |
| ffmpeg times out (>300 s) | Overlay skipped; raw video uploaded as-is |
| WO timezone lookup fails | Overlay uses UTC fallback; artifact is not failed |
| WO already `completed` at Phase 0 | Entire WO group skipped; remaining `requested` artifacts marked `failed` |
| `reused_from_artifact_id` not found | Artifact marked `failed` |
| `service_date` > `DOWNLOAD_TIMEOUT_DAYS` old | Remaining `requested` artifacts marked `timed-out`; video selection proceeds with available downloads |

---

## Related Documents

- [request-videos-service.md](request-videos-service.md) — Upstream service that creates artifacts with `status="requested"`
- [interface-contract.md](interface-contract.md) — FleetProvider ABC, Samsara retrieval API endpoints, GCS path conventions, DB schema, retry utilities
- [architecture.md](../architecture.md) — System-level architecture overview
