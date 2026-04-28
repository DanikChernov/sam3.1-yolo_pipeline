"""
Tests for src/request_videos_service.py — the HTTP wrapper around run_batch().
"""

import json
import pytest
from unittest.mock import patch

import os
os.environ.setdefault("LOCAL_RUNTIME", "true")
os.environ.setdefault("DB_CONNECTION_STRING", "postgresql://fake/fake")
os.environ.setdefault("DB_RO_CONNECTION_STRING", "postgresql://fake/fake")

from src.request_videos_service import app


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


@pytest.fixture
def run_batch_ok():
    result = {
        "routes": 1,
        "vehicles": 2,
        "work_orders": 10,
        "requested": 8,
        "reused": 1,
        "skipped": 1,
        "failed": 0,
    }
    with patch("src.request_videos_service.run_batch", return_value=result) as mock:
        yield mock


@pytest.fixture
def run_batch_partial():
    result = {
        "routes": 1,
        "vehicles": 1,
        "work_orders": 5,
        "requested": 3,
        "reused": 0,
        "skipped": 1,
        "failed": 1,
    }
    with patch("src.request_videos_service.run_batch", return_value=result) as mock:
        yield mock


# ---------------------------------------------------------------------------
# Health endpoints
# ---------------------------------------------------------------------------

class TestHealth:
    def test_health_live_returns_200(self, client):
        resp = client.get("/health/live")
        assert resp.status_code == 200
        assert resp.get_json()["status"] == "UP"

    def test_health_ready_returns_200(self, client):
        resp = client.get("/health/ready")
        assert resp.status_code == 200

    def test_health_returns_200(self, client):
        resp = client.get("/health")
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# POST /trigger — input validation
# ---------------------------------------------------------------------------

class TestTriggerValidation:
    def test_missing_body_returns_400(self, client):
        resp = client.post("/trigger", content_type="application/json")
        assert resp.status_code == 400
        assert "JSON body required" in resp.get_json()["error"]

    def test_empty_json_returns_400(self, client):
        resp = client.post("/trigger", json={})
        assert resp.status_code == 400
        data = resp.get_json()
        assert "Missing required fields" in data["error"]

    def test_missing_service_date_returns_400(self, client):
        resp = client.post("/trigger", json={
            "business_id": "abc",
            "time_range": "06:00-18:00",
        })
        assert resp.status_code == 400
        assert "service_date" in resp.get_json()["error"]

    def test_missing_time_range_returns_400(self, client):
        resp = client.post("/trigger", json={
            "business_id": "abc",
            "service_date": "2024-01-15",
        })
        assert resp.status_code == 400
        assert "time_range" in resp.get_json()["error"]

    def test_missing_business_id_returns_400(self, client):
        resp = client.post("/trigger", json={
            "service_date": "2024-01-15",
            "time_range": "06:00-18:00",
        })
        assert resp.status_code == 400
        assert "business_id" in resp.get_json()["error"]


# ---------------------------------------------------------------------------
# POST /trigger — success paths
# ---------------------------------------------------------------------------

class TestTriggerSuccess:
    def test_all_required_fields_returns_200(self, client, run_batch_ok):
        resp = client.post("/trigger", json={
            "business_id": "11111111-1111-1111-1111-111111111111",
            "service_date": "2024-01-15",
            "time_range": "06:00-18:00",
        })
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["status"] == "ok"
        assert data["requested"] == 8
        assert data["failed"] == 0

    def test_optional_fields_passed_to_run_batch(self, client, run_batch_ok):
        client.post("/trigger", json={
            "business_id": "11111111-1111-1111-1111-111111111111",
            "service_date": "2024-01-15",
            "time_range": "06:00-18:00",
            "route_id": "22222222-2222-2222-2222-222222222222",
            "vehicle_id": "TRUCK-001",
            "dry_run": True,
            "geofence_radius": 150.0,
        })
        _, kwargs = run_batch_ok.call_args
        assert kwargs["route_id"] == "22222222-2222-2222-2222-222222222222"
        assert kwargs["vehicle_id"] == "TRUCK-001"
        assert kwargs["dry_run"] is True
        assert kwargs["geofence_radius"] == 150.0

    def test_partial_failures_returns_207(self, client, run_batch_partial):
        resp = client.post("/trigger", json={
            "business_id": "11111111-1111-1111-1111-111111111111",
            "service_date": "2024-01-15",
            "time_range": "06:00-18:00",
        })
        assert resp.status_code == 207
        data = resp.get_json()
        assert data["failed"] == 1


# ---------------------------------------------------------------------------
# POST /trigger — error paths
# ---------------------------------------------------------------------------

class TestTriggerErrors:
    def test_no_routes_found_returns_400(self, client):
        with patch(
            "src.request_videos_service.run_batch",
            side_effect=ValueError("No routes found for date 2024-01-15"),
        ):
            resp = client.post("/trigger", json={
                "business_id": "11111111-1111-1111-1111-111111111111",
                "service_date": "2024-01-15",
                "time_range": "06:00-18:00",
            })
        assert resp.status_code == 400
        assert "No routes found" in resp.get_json()["error"]

    def test_unexpected_exception_returns_500(self, client):
        with patch(
            "src.request_videos_service.run_batch",
            side_effect=RuntimeError("DB exploded"),
        ):
            resp = client.post("/trigger", json={
                "business_id": "11111111-1111-1111-1111-111111111111",
                "service_date": "2024-01-15",
                "time_range": "06:00-18:00",
            })
        assert resp.status_code == 500
        assert resp.get_json()["error"] == "internal error"
