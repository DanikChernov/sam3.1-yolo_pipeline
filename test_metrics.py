from prometheus_client import start_http_server
import src.metrics as metrics
import time

start_http_server(9090)
print("Metrics server started at http://localhost:9090/metrics")

# Pub/Sub
metrics.pubsub_message("processed")
metrics.pubsub_message("processed")
metrics.pubsub_message("failed")

# Video downloads
metrics.video_downloaded("success")
metrics.video_downloaded("failed")

# Samsara API
metrics.samsara_request("retrieval", "POST", "200", 1.2)
metrics.samsara_request("retrieval", "POST", "429", 0.3)
metrics.samsara_request("media", "GET", "200", 0.8)
metrics.samsara_request("download", "GET", "200", 5.4)

# Latency
metrics.latency("artifact_processing", 12.3)
metrics.latency("db_driver_locations", 0.4)
metrics.latency("gcs_upload", 2.5)

# Health
metrics.update_health(db=True, db_ro=True, gcs=True, pubsub=False)

print("Done. Open http://localhost:9090/metrics")
print("Press Ctrl+C to stop.")

while True:
    time.sleep(1)
