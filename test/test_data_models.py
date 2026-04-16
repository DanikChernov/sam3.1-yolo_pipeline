"""
Tests for data models (Pydantic models and SQLAlchemy models).
"""

import uuid
import pytest
from datetime import date, datetime, timezone
from pydantic import ValidationError

from src.data_models import WorkOrderEvent, ContainerInfo, VideoArtifact, DriverLocation


class TestContainerInfo:
    """Tests for ContainerInfo model."""

    def test_valid_container_info(self):
        """Test creating a valid ContainerInfo."""
        container = ContainerInfo(
            container_id=uuid.uuid4(),
            container_location_lat=42.3601,
            container_location_long=-71.0589,
        )
        assert container.container_id is not None
        assert container.container_location_lat == 42.3601
        assert container.container_location_long == -71.0589

    def test_container_info_missing_fields(self):
        """Test that missing fields raise ValidationError."""
        with pytest.raises(ValidationError):
            ContainerInfo(container_id=uuid.uuid4())


class TestWorkOrderEvent:
    """Tests for WorkOrderEvent model."""

    def test_valid_work_order_event(self, sample_work_order_event):
        """Test creating a valid WorkOrderEvent."""
        event = WorkOrderEvent(**sample_work_order_event)
        assert event.work_order_id is not None
        assert event.event_type == "work_order.serviced"
        assert len(event.container) > 0

    def test_work_order_event_invalid_event_type(self, sample_work_order_event):
        """Test that invalid event_type raises ValidationError."""
        sample_work_order_event["event_type"] = "invalid.event"
        with pytest.raises(ValidationError):
            WorkOrderEvent(**sample_work_order_event)

    def test_work_order_event_missing_required_fields(self):
        """Test that missing required fields raise ValidationError."""
        with pytest.raises(ValidationError):
            WorkOrderEvent(
                event_type="work_order.serviced",
                work_order_id=uuid.uuid4(),
                # Missing other required fields
            )

    def test_work_order_event_default_metadata(self):
        """Test that metadata defaults to empty dict."""
        event = WorkOrderEvent(
            event_type="work_order.serviced",
            work_order_id=uuid.uuid4(),
            business_id=uuid.uuid4(),
            route_id=uuid.uuid4(),
            account_id=uuid.uuid4(),
            service_date=date.today(),
            location_lat=42.3601,
            location_long=-71.0589,
            container=[],
            file_path="test.mp4",
            timestamp=datetime.now(timezone.utc),
        )
        assert event.metadata == {}

    def test_work_order_event_with_metadata(self, sample_work_order_event):
        """Test WorkOrderEvent with custom metadata."""
        sample_work_order_event["metadata"] = {"key": "value", "number": 42}
        event = WorkOrderEvent(**sample_work_order_event)
        assert event.metadata == {"key": "value", "number": 42}

    def test_work_order_event_dict_conversion(self, sample_work_order_event):
        """Test converting WorkOrderEvent to dict."""
        event = WorkOrderEvent(**sample_work_order_event)
        event_dict = event.dict()
        assert isinstance(event_dict, dict)
        assert event_dict["work_order_id"] == event.work_order_id
        assert event_dict["event_type"] == "work_order.serviced"


class TestVideoArtifact:
    """Tests for VideoArtifact SQLAlchemy model."""

    def test_video_artifact_creation(self):
        """Test creating a VideoArtifact instance."""
        artifact = VideoArtifact(
            work_order_id=uuid.uuid4(),
            business_id=uuid.uuid4(),
            route_id=uuid.uuid4(),
            account_id=uuid.uuid4(),
            service_date=date.today(),
            file_path="test/video.mp4",
        )
        assert artifact.business_id is not None
        assert artifact.file_path == "test/video.mp4"
        assert artifact.metadata_json is None

    def test_video_artifact_with_metadata(self):
        """Test VideoArtifact with metadata_json."""
        metadata = {"vehicle_id": "123", "start_time": "2024-01-01T00:00:00Z"}
        artifact = VideoArtifact(
            work_order_id=uuid.uuid4(),
            business_id=uuid.uuid4(),
            route_id=uuid.uuid4(),
            account_id=uuid.uuid4(),
            service_date=date.today(),
            file_path="test/video.mp4",
            metadata_json=metadata,
        )
        assert artifact.metadata_json == metadata

    def test_video_artifact_custom_status(self):
        """Test VideoArtifact with custom status."""
        artifact = VideoArtifact(
            work_order_id=uuid.uuid4(),
            business_id=uuid.uuid4(),
            route_id=uuid.uuid4(),
            account_id=uuid.uuid4(),
            service_date=date.today(),
            file_path="test/video.mp4",
            status="completed",
        )
        assert artifact.status == "completed"


class TestDriverLocation:
    """Tests for DriverLocation SQLAlchemy model."""

    def test_driver_location_creation(self):
        """Test creating a DriverLocation instance."""
        location = DriverLocation(
            business_id=uuid.uuid4(),
            route_id=uuid.uuid4(),
            service_date=date.today(),
            geo_location="POINT(-71.0589 42.3601)",
            location_timestamp=1234567890000,
        )
        assert location.business_id is not None
        assert location.geo_location == "POINT(-71.0589 42.3601)"
        assert location.location_timestamp == 1234567890000
