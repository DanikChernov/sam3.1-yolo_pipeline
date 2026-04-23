"""
Pytest configuration and shared fixtures for vision-core tests.
"""

import os
import sys
import uuid
from datetime import datetime, date, timezone, timedelta
from unittest.mock import MagicMock, Mock
from typing import Dict, Any


def pytest_configure(config):
    """
    Runs before any test module is imported.
    Sets LOCAL_RUNTIME so that src/main.py skips Google Cloud Logging
    initialization at module level (which requires GCP credentials).
    """
    os.environ.setdefault("LOCAL_RUNTIME", "true")

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# Add src to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from src.data_models import WorkOrderEvent, ContainerInfo, VideoArtifact, DriverLocation


@pytest.fixture
def sample_work_order_event() -> Dict[str, Any]:
    """Fixture providing a sample work order event dictionary."""
    return {
        "event_type": "work_order.serviced",
        "work_order_id": str(uuid.uuid4()),
        "business_id": str(uuid.uuid4()),
        "route_id": str(uuid.uuid4()),
        "account_id": str(uuid.uuid4()),
        "service_date": date.today().isoformat(),
        "location_lat": 42.3601,
        "location_long": -71.0589,
        "container": [
            {
                "container_id": str(uuid.uuid4()),
                "container_location_lat": 42.3601,
                "container_location_long": -71.0589,
            }
        ],
        "file_path": f"videos/{date.today().isoformat()}/test-video-{uuid.uuid4()}.mp4",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "metadata": {"test": True},
    }


@pytest.fixture
def sample_work_order_event_model(sample_work_order_event) -> WorkOrderEvent:
    """Fixture providing a validated WorkOrderEvent model."""
    return WorkOrderEvent(**sample_work_order_event)


@pytest.fixture
def mock_db_session():
    """Fixture providing a mock database session."""
    session = MagicMock()
    session.query = MagicMock()
    session.add = MagicMock()
    session.commit = MagicMock()
    session.rollback = MagicMock()
    session.close = MagicMock()
    session.execute = MagicMock()
    return session


@pytest.fixture
def mock_gcs_client():
    """Fixture providing a mock GCS client."""
    client = MagicMock()
    bucket = MagicMock()
    blob = MagicMock()
    client.bucket.return_value = bucket
    bucket.blob.return_value = blob
    bucket.exists.return_value = True
    blob.upload_from_filename = MagicMock()
    return client


@pytest.fixture
def mock_pubsub_subscriber():
    """Fixture providing a mock Pub/Sub subscriber."""
    subscriber = MagicMock()
    future = MagicMock()
    subscriber.subscribe.return_value = future
    return subscriber, future


@pytest.fixture
def sample_gps_locations():
    """Fixture providing sample GPS location data."""
    base_time = datetime.now(timezone.utc).timestamp()
    return [
        {
            "geo_location": "0101000020E610000000000000000000000000000000000000",  # Mock EWKB
            "location_timestamp": int(
                (base_time + i * 10) * 1000
            ),  # 10 second intervals
        }
        for i in range(10)
    ]


@pytest.fixture
def sample_trajectory_dataframe():
    """Fixture providing a sample trajectory DataFrame."""
    import pandas as pd
    import numpy as np

    base_time = datetime.now(timezone.utc).timestamp()
    n_points = 20

    # Create trajectory with some stops
    timestamps = [base_time + i * 5 for i in range(n_points)]
    lats = [42.36 + np.sin(i * 0.1) * 0.001 for i in range(n_points)]
    lons = [-71.05 + np.cos(i * 0.1) * 0.001 for i in range(n_points)]

    # Add some stationary points (stop)
    for i in range(5, 10):
        lats[i] = lats[5]
        lons[i] = lons[5]

    df = pd.DataFrame(
        {
            "timestamp": timestamps,
            "lat": lats,
            "lon": lons,
        }
    )

    # Add UTM coordinates (simplified)
    df["x"] = (df["lon"] + 71.05) * 111000  # Rough conversion
    df["y"] = (df["lat"] - 42.36) * 111000

    return df


@pytest.fixture
def mock_samsara_api_response():
    """Fixture providing mock Samsara API responses."""
    return {
        "retrieval": {
            "data": {"retrievalId": "test-retrieval-id-123", "quotaStatus": "available"}
        },
        "media": {
            "data": {
                "media": [
                    {
                        "mediaType": "videoHighRes",
                        "startTime": "2024-01-01T12:00:00Z",
                        "endTime": "2024-01-01T12:01:00Z",
                        "urlInfo": {"url": "https://example.com/video.mp4"},
                        "availableAtTime": "2024-01-01T12:05:00Z",
                    }
                ]
            }
        },
    }


@pytest.fixture
def mock_environment_variables(monkeypatch):
    """Fixture that sets up mock environment variables."""
    env_vars = {
        "VIDEO_BUCKET": "test-bucket",
        "SAMSARA_API_KEY": "test-api-key",
        "TOPIC_WO_STATUS_EVENTS": "test-topic",
        "TOPIC_WO_STATUS_EVENTS_DLQ": "test-topic-dlq",
        "SUBSCRIPTION_WO_STATUS_EVENTS": "test-subscription",
        "SUBSCRIPTION_WO_STATUS_EVENTS_DLQ": "test-subscription-dlq",
        "DB_CONNECTION_STRING": "postgresql://test:test@localhost/test",
        "DB_RO_CONNECTION_STRING": "postgresql://test:test@localhost/test_ro",
        "GOOGLE_CLOUD_PROJECT": "test-project",
    }
    for key, value in env_vars.items():
        monkeypatch.setenv(key, value)
    return env_vars
