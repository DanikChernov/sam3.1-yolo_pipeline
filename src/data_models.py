import uuid
from typing import List, Dict, Any, Optional
from datetime import date, datetime

from pydantic import BaseModel, Field
from sqlalchemy import (
    Column,
    Integer,
    String,
    Date,
    DateTime,
    Numeric,
    BigInteger,
    Text,
)
from sqlalchemy.orm import declarative_base
from sqlalchemy.dialects.postgresql import UUID as PG_UUID, JSONB

Base = declarative_base()


class VideoArtifact(Base):
    __tablename__ = "video_artifacts"
    __table_args__ = {"schema": "vision"}

    id = Column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    work_order_id = Column(PG_UUID(as_uuid=True), index=True, nullable=False)
    business_id = Column(PG_UUID(as_uuid=True), index=True, nullable=False)
    route_id = Column(PG_UUID(as_uuid=True), index=True, nullable=False)
    account_id = Column(PG_UUID(as_uuid=True), nullable=False)
    service_date = Column(Date, index=True, nullable=False)
    file_path = Column(String, nullable=False)
    status = Column(
        String, default="pending"
    )  # 'pending', 'processing', 'completed', 'failed'
    duration_seconds = Column(Numeric, nullable=True)
    file_size_bytes = Column(BigInteger, nullable=True)
    metadata_json = Column(JSONB, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    error_message = Column(Text, nullable=True)


class DriverLocation(Base):
    __tablename__ = "driver_location"
    __table_args__ = {"schema": "hh_core"}

    # Assuming standard fields for a location table + required query fields
    # Primary key assumption: id
    id = Column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    business_id = Column(PG_UUID(as_uuid=True), index=True, nullable=False)
    route_id = Column(PG_UUID(as_uuid=True), index=True, nullable=False)
    service_date = Column(Date, index=True, nullable=False)
    geo_location = Column(String, nullable=False)  # Assumed format
    location_timestamp = Column(Integer, nullable=False, index=True)  # unix timestamp


class ContainerInfo(BaseModel):
    container_id: uuid.UUID
    container_location_lat: float
    container_location_long: float


class WorkOrderEvent(BaseModel):
    event_type: str = Field(..., regex=r"^work_order\.serviced$")
    work_order_id: uuid.UUID
    business_id: uuid.UUID
    route_id: uuid.UUID
    account_id: uuid.UUID
    service_date: date
    location_lat: float
    location_long: float
    container: List[ContainerInfo]
    file_path: str
    timestamp: datetime
    metadata: Dict[str, Any] = Field(default_factory=dict)
