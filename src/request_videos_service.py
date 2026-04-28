import logging
import os
import sys

from flask import Flask, jsonify, request

import google.cloud.logging

from scripts.request_videos import run_batch

app = Flask(__name__)

if "LOCAL_RUNTIME" not in os.environ:
    google.cloud.logging.Client().setup_logging()
else:
    logging.basicConfig(
        level=logging.DEBUG, format="%(asctime)s - %(levelname)s - %(message)s"
    )

logger = logging.getLogger(__name__)

_REQUIRED_FIELDS = {"business_id", "service_date", "time_range"}


@app.post("/trigger")
def trigger():
    body = request.get_json(silent=True)
    if body is None:
        return jsonify({"error": "JSON body required"}), 400

    missing = _REQUIRED_FIELDS - body.keys()
    if missing:
        return jsonify({"error": f"Missing required fields: {sorted(missing)}"}), 400

    try:
        result = run_batch(
            business_id=body["business_id"],
            service_date=body["service_date"],
            time_range=body["time_range"],
            route_id=body.get("route_id"),
            vehicle_id=body.get("vehicle_id"),
            dry_run=bool(body.get("dry_run", False)),
            geofence_radius=float(body.get("geofence_radius", 100)),
        )
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error(f"/trigger failed: {e}", exc_info=True)
        return jsonify({"error": "internal error"}), 500

    status_code = 200 if result["failed"] == 0 else 207
    return jsonify({"status": "ok", **result}), status_code


@app.get("/health/live")
@app.get("/health/ready")
@app.get("/health")
def health():
    return jsonify({"status": "UP"}), 200


if __name__ == "__main__":
    missing_env = [v for v in ("DB_CONNECTION_STRING", "DB_RO_CONNECTION_STRING") if not os.getenv(v)]
    if missing_env:
        logger.error(f"Missing required env vars: {missing_env}")
        sys.exit(1)

    port = int(os.getenv("PORT", "8080"))
    app.run(host="0.0.0.0", port=port)
