"""Shared utilities for all fleet provider modules."""
import uuid
from datetime import datetime, timezone, timedelta
import logging

from src.db import get_business_name

logger = logging.getLogger(__name__)


def _resolve_business_name(business_id: uuid.UUID) -> str:
    """Look up the business name from the database.

    Raises:
        ValueError: If the business name cannot be resolved.
    """
    name = get_business_name(business_id)
    if not name:
        raise ValueError(
            f"Could not resolve business_name for business_id={business_id}"
        )
    return name


def parse_iso_datetime(dt_str: str) -> datetime:
    """Parse ISO 8601 datetime string to a UTC-aware datetime object."""
    if not isinstance(dt_str, str):
        raise ValueError(f"Expected string, got {type(dt_str)}")

    if dt_str.endswith("Z"):
        dt_str = dt_str[:-1] + "+00:00"

    for fmt in [
        "%Y-%m-%dT%H:%M:%S.%f%z",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%d %H:%M:%S.%f%z",
        "%Y-%m-%d %H:%M:%S%z",
    ]:
        try:
            return datetime.strptime(dt_str, fmt)
        except ValueError:
            continue

    for fmt in [
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S.%f",
        "%Y-%m-%d %H:%M:%S",
    ]:
        try:
            return datetime.strptime(dt_str, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue

    raise ValueError(f"Unable to parse datetime string: {dt_str!r}")


def format_iso_datetime(dt: datetime) -> str:
    """Format datetime to ISO 8601 UTC string (YYYY-MM-DDTHH:MM:SSZ)."""
    if dt.tzinfo is None:
        utc_dt = dt.replace(tzinfo=timezone.utc)
    else:
        utc_dt = dt.astimezone(timezone.utc)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def datetime_to_iso_utc(dt: datetime) -> str:
    """Convert datetime to ISO UTC string, rounded to the nearest second."""
    if dt.tzinfo is None:
        utc_dt = dt
    else:
        utc_dt = dt.astimezone(timezone.utc)
    rounded = (utc_dt + timedelta(seconds=0.5)).replace(microsecond=0)
    return rounded.strftime("%Y-%m-%dT%H:%M:%SZ")
