from prometheus_client import Counter, Histogram, Gauge

# --- Provider API metrics (all providers) ---

provider_api_requests_total = Counter(
    "vision_provider_api_requests_total",
    "Fleet provider API request outcomes",
    ["provider", "operation", "status"],  # status: success, failed
)

provider_api_request_duration_seconds = Histogram(
    "vision_provider_api_request_duration_seconds",
    "Fleet provider API request duration in seconds",
    ["provider", "operation"],
    buckets=[0.1, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0],
)

# --- GCS operation metrics ---

gcs_operations_total = Counter(
    "vision_gcs_operations_total",
    "GCS operation outcomes",
    ["operation", "status"],  # operation: upload/download/copy, status: success/failed
)

# --- Samsara API metrics ---

SAMSARA_REQUESTS_TOTAL = Counter(
    'samsara_api_requests_total',
    'Total Samsara API requests',
    ['endpoint', 'method', 'status_code']
)

SAMSARA_RATE_LIMITS = Counter(
    'samsara_api_rate_limits_total',
    'Samsara API 429 rate limit responses',
    ['endpoint']
)

SAMSARA_REQUEST_DURATION = Histogram(
    'samsara_api_request_duration_seconds',
    'Samsara API request latency',
    ['endpoint'],
    buckets=[0.1, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0]
)

# --- Health metrics ---

vision_db_up = Gauge("vision_db_up", "PostgreSQL RW connection status (1=up, 0=down)")
vision_db_ro_up = Gauge("vision_db_ro_up", "PostgreSQL RO connection status (1=up, 0=down)")
vision_gcs_up = Gauge("vision_gcs_up", "GCS bucket connection status (1=up, 0=down)")
vision_pubsub_up = Gauge("vision_pubsub_up", "Pub/Sub connection status (1=up, 0=down)")

# --- Vision service metrics ---

pubsub_messages_total = Counter(
    "vision_pubsub_messages_total",
    "Pub/Sub messages processed by the service",
    ["outcome"],  # processed, failed
)

video_downloads_total = Counter(
    "vision_video_downloads_total",
    "Video downloads and GCS uploads",
    ["status"],  # success, failed
)

video_batch_requests_total = Counter(
    "vision_video_batch_requests_total",
    "Video request outcomes from batch processing",
    ["outcome"],  # requested, reused, skipped, failed
)

vision_latency_seconds = Histogram(
    "vision_latency_seconds",
    "Operation latency in seconds",
    ["operation"],  # artifact_processing, db_driver_locations, gcs_upload
    buckets=[0.1, 0.5, 1, 2, 5, 10, 30, 60, 120, 300]
)


# --- Public helpers ---

def provider_request(provider: str, operation: str, status: str, duration: float):
    provider_api_requests_total.labels(provider=provider, operation=operation, status=status).inc()
    provider_api_request_duration_seconds.labels(provider=provider, operation=operation).observe(duration)


def gcs_operation(operation: str, status: str):
    gcs_operations_total.labels(operation=operation, status=status).inc()


def samsara_request(endpoint: str, method: str, status_code: str, duration: float):
    SAMSARA_REQUESTS_TOTAL.labels(endpoint=endpoint, method=method, status_code=status_code).inc()
    SAMSARA_REQUEST_DURATION.labels(endpoint=endpoint).observe(duration)
    if status_code == "429":
        SAMSARA_RATE_LIMITS.labels(endpoint=endpoint).inc()
    provider_request("samsara", endpoint, "success" if status_code == "200" else "failed", duration)


def pubsub_message(outcome: str):
    pubsub_messages_total.labels(outcome=outcome).inc()


def video_downloaded(status: str):
    video_downloads_total.labels(status=status).inc()


def video_batch_request(outcome: str):
    video_batch_requests_total.labels(outcome=outcome).inc()


def latency(operation: str, seconds: float):
    vision_latency_seconds.labels(operation=operation).observe(seconds)


def update_health(db: bool, db_ro: bool, gcs: bool, pubsub: bool):
    vision_db_up.set(1 if db else 0)
    vision_db_ro_up.set(1 if db_ro else 0)
    vision_gcs_up.set(1 if gcs else 0)
    vision_pubsub_up.set(1 if pubsub else 0)
