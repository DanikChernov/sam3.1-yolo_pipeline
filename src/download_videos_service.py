import logging
import os
import sys

from flask import Flask, jsonify

import google.cloud.logging

from scripts.download_videos import run_batch

app = Flask(__name__)

if "LOCAL_RUNTIME" not in os.environ:
    google.cloud.logging.Client().setup_logging()
else:
    logging.basicConfig(
        level=logging.DEBUG, format="%(asctime)s - %(levelname)s - %(message)s"
    )

logger = logging.getLogger(__name__)


@app.get("/health/live")
@app.get("/health/ready")
@app.get("/health")
def health():
    return jsonify({"status": "UP"}), 200


if __name__ == "__main__":
    missing_env = [
        v for v in ("DB_CONNECTION_STRING", "DB_RO_CONNECTION_STRING", "VIDEO_BUCKET")
        if not os.getenv(v)
    ]
    if missing_env:
        logger.error(f"Missing required env vars: {missing_env}")
        sys.exit(1)

    try:
        result = run_batch()
    except RuntimeError as e:
        logger.error(str(e))
        sys.exit(1)

    logger.info(
        f"Batch complete: {result['downloaded']} downloaded, "
        f"{result['unavailable']} unavailable, {result['failed']} failed"
    )
    sys.exit(0)
