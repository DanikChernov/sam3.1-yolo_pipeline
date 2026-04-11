# Architecture

## Overview

The Vision Pipeline is a Python microservice that generates video verification clips for work order interactions in the Hero Vision product line. When a work order status changes (serviced, skipped, or exception), the service retrieves GPS trajectory data and corresponding video footage from Samsara cameras to create MP4 verification clips stored in Google Cloud Storage.

**Key Capabilities:**
- Event-driven video generation triggered by work order status changes
- GPS trajectory matching to identify relevant video segments
- Integration with Samsara API for video retrieval
- Per-hauler API key management via Secret Manager
- Metadata storage in PostgreSQL for video artifact tracking

---

## System Architecture
```mermaid
graph TB
    WO[WO Service]
    NewService[New Python Service<br/>Vision Pipeline]
    PubSub[Pub/Sub Topic<br/>wo-status-events]
    Storage[Cloud Storage<br/>GCS Bucket]
    CRM[(CRM DB<br/>hh_core)]
    VisionSchema[(Vision Schema<br/>hh_core.vision<br/><br/>Metadata tied to video)]
    
    WO -->|Status Event| PubSub
    PubSub -->|Subscribe| NewService
    
    NewService -->|Upload| Storage
    NewService -->|read/write access| VisionSchema
    NewService -->|readonly access to<br/>driver_location| CRM
    
    NewService -.->|API Key per hauler| SecretMgr[Secret Manager]
    NewService -.->|vision-pipeline| SamsaraAPI[Samsara API]
    
    classDef service fill:#e1f5ff,stroke:#333,stroke-width:2px
    classDef storage fill:#fff4e1,stroke:#333,stroke-width:2px
    classDef database fill:#e8f5e9,stroke:#333,stroke-width:2px
    classDef external fill:#fce4ec,stroke:#333,stroke-width:2px
    
    class WO,NewService service
    class Storage,PubSub storage
    class CRM,VisionSchema database
    class SecretMgr,SamsaraAPI external
    
    note1[Event Payload:<br/>- WO ID<br/>- location lat/long<br/>- Business ID<br/>- Route ID<br/>- Account ID<br/>- Service Date<br/>- File Path]
    
    PubSub -.-> note1
    
    style note1 fill:#ffffcc,stroke:#999,stroke-width:1px,stroke-dasharray: 5 5
```

---

## Sequence Flow
```mermaid
sequenceDiagram
    participant WO as WO Service
    participant PS as Pub/Sub
    participant VP as Vision Pipeline
    participant CRM as CRM DB
    participant SM as Secret Manager
    participant SA as Samsara API
    participant GCS as Cloud Storage
    participant DB as Vision Schema
    
    WO->>PS: Publish WO status event
    Note over PS: Event includes WO ID,<br/>event_type, location,<br/>route, timestamp, etc.
    
    VP->>PS: Pull subscription (consume event)
    VP->>DB: Check if video exists for this specific event
    Note over VP,DB: Check by work_order_id + event_type + timestamp<br/>to allow multiple videos per WO
    
    alt Video for this event already exists
        VP->>PS: Acknowledge message (skip duplicate processing)
    else New video event
        VP->>DB: Insert record (status: processing)
        Note over DB: Unique constraint on<br/>(work_order_id, event_type, event_timestamp)
        VP->>SM: Retrieve Samsara API key for hauler
        VP->>CRM: Query driver_location for GPS breadcrumbs
        
        VP->>SA: Request video clips for time range
        SA-->>VP: Return video data
        
        VP->>VP: Generate MP4 video from clips
        Note over VP: File path includes timestamp<br/>to support multiple videos
        VP->>GCS: Upload video to bucket
        Note over GCS: videos/{business_id}/{service_date}/{wo_id}/<br/>video_{event_type}_{timestamp}.mp4
        VP->>DB: Update record (status: completed, file_path, metadata)
        VP->>PS: Acknowledge message
    end
    
    alt Error occurs
        VP->>DB: Update record (status: failed, error_message)
        VP->>PS: Acknowledge message (send to dead letter)
    end
```

---

## Components

### Vision Pipeline Service

**Technology Stack:**
- **Language:** Python 3.10
- **Framework:** Flask (REST API)
- **Deployment:** Google Kubernetes Engine (GKE)
- **Container:** Docker
- **Messaging:** Google Cloud Pub/Sub (pull subscription)

**Responsibilities:**
- Consume work order status events from Pub/Sub
- Query GPS trajectory data from CRM database
- Retrieve video clips from Samsara API
- Generate MP4 videos using ffmpeg
- Upload videos to Google Cloud Storage
- Persist metadata in vision schema
- Handle errors and retries with idempotency

**API Endpoints:**
- `GET /health` - Health check for liveness probe
- `GET /ready` - Readiness check for traffic routing
- `GET /metrics` - Prometheus metrics endpoint

### Pub/Sub Event Pipeline

**Project:** `hh-product`

**Topics:**

| Environment | Main Topic | Dead Letter Topic |
|-------------|------------|-------------------|
| development | `dev1-wo-status-events` | `dev1-wo-status-events-dlq` |
| release-candidate | `rc-wo-status-events` | `rc-wo-status-events-dlq` |
| staging | `staging-wo-status-events` | `staging-wo-status-events-dlq` |
| preview | `preview-wo-status-events` | `preview-wo-status-events-dlq` |
| live | `live-wo-status-events` | `live-wo-status-events-dlq` |

**Subscriptions:**

| Environment | Main Subscription | DLQ Subscription |
|-------------|-------------------|------------------|
| development | `dev1-wo-status-events-sub-vision` | `dev1-wo-status-events-sub-dlq` |
| release-candidate | `rc-wo-status-events-sub-vision` | `rc-wo-status-events-sub-dlq` |
| staging | `staging-wo-status-events-sub-vision` | `staging-wo-status-events-sub-dlq` |
| preview | `preview-wo-status-events-sub-vision` | `preview-wo-status-events-sub-dlq` |
| live | `live-wo-status-events-sub-vision` | `live-wo-status-events-sub-dlq` |

**Naming Convention:**
- Topics: `{env}-wo-status-events` / `{env}-wo-status-events-dlq`
- Subscriptions: `{env}-wo-status-events-sub-vision` / `{env}-wo-status-events-sub-dlq`

**Event Schema:**
```json
{
  "event_type": "work_order.serviced | work_order.skipped | work_order.exception",
  "work_order_id": "uuid",
  "business_id": "uuid",
  "route_id": "uuid",
  "account_id": "uuid",
  "service_date": "YYYY-MM-DD",
  "location_lat": 0.0,
  "location_long": 0.0,
  "container_location_lat": 0.0,
  "container_location_long": 0.0,
  "file_path": "videos/{business_id}/{service_date}/{wo_id}/video.mp4",
  "timestamp": "ISO8601",
  "metadata": {}
}
```

**Configuration:**
- Message retention: 7 days
- Acknowledgment deadline: 60 seconds
- Max retry attempts: 3 (then send to dead letter queue)

### Cloud Storage

**Bucket:** `hh-vision-videos-{env}` (e.g., `hh-vision-videos-prod`)

**Structure:**
```
/videos/{business_id}/{service_date}/{work_order_id}/
  └── video_{timestamp}.mp4
```

**Policies:**
- Archival: Move to archive storage after 90 days
- Versioning: Enabled
- Access: Vision Pipeline service account has write access

### Secret Manager

**Secret Naming Convention:**
- Format: `samsara-api-key-{business_id}` or `samsara-api-key-{hauler_name}`
- Access: Vision Pipeline service account has read access only

---

## Data Model

### Vision Schema (`hh_core.vision`)

#### `video_artifacts` Table

| Column | Type | Description |
|--------|------|-------------|
| `id` | UUID | Primary key |
| `work_order_id` | UUID | Foreign key to work_orders table (indexed) |
| `business_id` | UUID | Business/hauler identifier (indexed) |
| `route_id` | UUID | Route identifier (indexed) |
| `account_id` | UUID | Account identifier |
| `service_date` | DATE | Date of service (indexed) |
| `file_path` | VARCHAR | Full GCS path to video file |
| `status` | VARCHAR | `pending`, `processing`, `completed`, `failed` |
| `duration_seconds` | DECIMAL | Video duration |
| `file_size_bytes` | BIGINT | File size in bytes |
| `metadata_json` | JSONB | Additional metadata (flexible) |
| `created_at` | TIMESTAMP | Record creation time |
| `updated_at` | TIMESTAMP | Last update time |
| `error_message` | TEXT | Error details if failed (nullable) |

**Indexes:**
- Composite: `(work_order_id, created_at)`
- Composite: `(business_id, service_date)`

---

## External Dependencies

### Samsara API

**Purpose:** Retrieve video clips from truck-mounted cameras

**Authentication:** Per-hauler API keys stored in Secret Manager

**Key Endpoints Used:**
- Video clip retrieval by time range and device ID
- Device/vehicle information lookup

**Rate Limiting:** Monitored via metrics; retry with exponential backoff on 429 responses

### CRM Database (`hh_core`)

**Access:** Read-only user for `driver_location` table

**Query Pattern:**
- Filter by route_id and time window (±15 minutes from service_date)
- Calculate proximity to work order location using PostGIS functions
- Identify trajectory segments for video extraction

---

## Security & Access Control

### API Key Management

- Samsara API keys stored in Google Secret Manager
- Per-hauler key isolation (separate secrets)
- Vision Pipeline service account has read-only access to secrets
- Keys rotated according to security policy (documented separately)

### Database Access

**Read-Only User (`vision_pipeline_ro`):**
- Access: `SELECT` on `driver_location` table only
- Purpose: Query GPS trajectories

**Read-Write User (`vision_pipeline_rw`):**
- Access: `SELECT`, `INSERT`, `UPDATE` on `vision` schema
- No access to other schemas
- Row-level security policies (if multi-tenancy required)

### Video Access

- Videos stored with hauler-specific prefixes in GCS
- Signed URLs generated with 24-hour expiry for frontend access
- Audit logging enabled for all GCS access
- No public access to bucket

---

## Deployment

### Infrastructure

- **Platform:** Google Kubernetes Engine (GKE)
- **Project:** `hh-product`
- **Namespace:** `vision-pipeline` (or default with labels)


### Scaling Strategy

- **TBD

### CI/CD Pipeline

1. **Build:** Docker image built on commit
2. **Test:** Unit and integration tests run in CI
3. **Deploy:** Automated deployment to GKE via Cloud Build
4. **Rollback:** Previous image versions retained for quick rollback


---

## Environment Variables

The Vision Pipeline service is configured via environment variables injected by the Helm chart.

### Application Configuration

| Variable | Source | Description | Default |
|----------|--------|-------------|---------|
| `LOG_LEVEL` | ConfigMap | Logging verbosity (`debug`, `info`, `warn`, `error`) | `info` |
| `LOG_FORMAT` | ConfigMap | Log output format (`json` or `text`) | `json` |
| `PORT` | ConfigMap | HTTP server port | `8080` |
| `METRICS_PORT` | ConfigMap | Prometheus metrics port | `9090` |
| `ENVIRONMENT` | ConfigMap | Deployment environment name | varies |

### GCP Integration

| Variable | Source | Description | Example |
|----------|--------|-------------|---------|
| `GCP_PROJECT` | ConfigMap | GCP project ID | `hh-product` |
| `VIDEO_BUCKET` | ConfigMap | GCS bucket for video storage | `hh-vision-videos-live` |

### Pub/Sub Configuration

| Variable | Source | Description |
|----------|--------|-------------|
| `TOPIC_WO_STATUS_EVENTS` | ConfigMap | Work order status events topic |
| `TOPIC_WO_STATUS_EVENTS_DLQ` | ConfigMap | Dead letter queue topic |
| `SUBSCRIPTION_WO_STATUS_EVENTS` | ConfigMap | Main subscription for work order events |
| `SUBSCRIPTION_WO_STATUS_EVENTS_DLQ` | ConfigMap | DLQ subscription |

### Secrets

Secrets are injected via the GKE Secret Manager CSI driver. They can be accessed either as environment variables (when `syncToK8sSecrets: true`) or as mounted files.

| Variable | File Path Alternative | Description |
|----------|----------------------|-------------|
| `SAMSARA_API_KEY` | `/mnt/secrets/samsara-api-key` | Samsara API key for video retrieval |
| `DB_CONNECTION_STRING` | `/mnt/secrets/db-connection-string` | PostgreSQL connection string (read-write) |
| `DB_RO_CONNECTION_STRING` | `/mnt/secrets/db-ro-connection-string` | PostgreSQL connection string (read-only) |

When using file-based secrets, these additional variables are set:

| Variable | Description |
|----------|-------------|
| `SECRETS_PATH` | Base path for mounted secrets (`/mnt/secrets`) |
| `SAMSARA_API_KEY_FILE` | Full path to Samsara API key file |
| `DB_CONNECTION_STRING_FILE` | Full path to DB connection string file |
| `DB_RO_CONNECTION_STRING_FILE` | Full path to read-only DB connection string file |


---

## References
