from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime
import json
import logging
from pathlib import Path
from typing import Any, Iterable, Literal, Sequence


BBox = tuple[float, float, float, float]
Timestamp = float | int | datetime
DetectionReason = Literal["consecutive_inside", "disappeared_after_zone_entry"]


@dataclass(slots=True, frozen=True)
class PickupZone:
    x_min: float = 0.35
    x_max: float = 0.65
    y_min: float = 0.65
    y_max: float = 1.0

    def __post_init__(self) -> None:
        if not (0.0 <= self.x_min < self.x_max <= 1.0):
            raise ValueError("PickupZone x bounds must satisfy 0 <= x_min < x_max <= 1.")
        if not (0.0 <= self.y_min < self.y_max <= 1.0):
            raise ValueError("PickupZone y bounds must satisfy 0 <= y_min < y_max <= 1.")

    @classmethod
    def default(cls) -> "PickupZone":
        return cls()

    def contains(self, nx: float, ny: float, padding: float = 0.0) -> bool:
        return (
            self.x_min - padding <= nx <= self.x_max + padding
            and self.y_min - padding <= ny <= self.y_max + padding
        )

    def membership_strength(self, nx: float, ny: float) -> float:
        if not self.contains(nx, ny):
            return 0.0

        half_width = max((self.x_max - self.x_min) * 0.5, 1e-6)
        half_height = max((self.y_max - self.y_min) * 0.5, 1e-6)
        x_score = min(nx - self.x_min, self.x_max - nx) / half_width
        y_score = min(ny - self.y_min, self.y_max - ny) / half_height
        return max(0.0, min(1.0, (x_score + y_score) * 0.5))

    def as_pixels(self, frame_width: int, frame_height: int) -> tuple[int, int, int, int]:
        return (
            int(self.x_min * frame_width),
            int(self.y_min * frame_height),
            int(self.x_max * frame_width),
            int(self.y_max * frame_height),
        )


@dataclass(slots=True, frozen=True)
class PickupEvent:
    track_id: int
    timestamp: Timestamp
    frame_index: int
    confidence: float
    bbox: BBox
    normalized_bottom_center: tuple[float, float]
    reason: DetectionReason


@dataclass(slots=True, frozen=True)
class TrackBoxRecord:
    track_id: int
    frame_index: int
    timestamp: Timestamp
    bbox: BBox


@dataclass(slots=True, frozen=True)
class PickupDetectorConfig:
    frame_width: int
    frame_height: int
    zone: PickupZone = field(default_factory=PickupZone.default)
    min_consecutive_frames: int = 3
    disappearance_timeout_frames: int = 2
    cooldown_frames: int = 24
    outside_grace_frames: int = 1
    border_tolerance: float = 0.015
    smoothing_alpha: float = 0.6
    max_frame_gap: int = 2
    track_expiry_frames: int = 120
    min_zone_membership_to_arm: float = 0.1
    min_zone_membership_for_disappearance: float = 0.2
    allow_initial_inside_candidate: bool = False
    debug: bool = False

    def __post_init__(self) -> None:
        if self.frame_width <= 0 or self.frame_height <= 0:
            raise ValueError("Frame dimensions must be positive.")
        if self.min_consecutive_frames <= 0:
            raise ValueError("min_consecutive_frames must be positive.")
        if self.disappearance_timeout_frames <= 0:
            raise ValueError("disappearance_timeout_frames must be positive.")
        if self.cooldown_frames < 0:
            raise ValueError("cooldown_frames cannot be negative.")
        if self.outside_grace_frames < 0:
            raise ValueError("outside_grace_frames cannot be negative.")
        if not (0.0 <= self.border_tolerance <= 0.25):
            raise ValueError("border_tolerance must be between 0.0 and 0.25.")
        if not (0.0 < self.smoothing_alpha <= 1.0):
            raise ValueError("smoothing_alpha must be in the interval (0.0, 1.0].")
        if self.max_frame_gap <= 0:
            raise ValueError("max_frame_gap must be positive.")
        if self.track_expiry_frames <= 0:
            raise ValueError("track_expiry_frames must be positive.")
        if not (0.0 <= self.min_zone_membership_to_arm <= 1.0):
            raise ValueError("min_zone_membership_to_arm must be between 0.0 and 1.0.")
        if not (0.0 <= self.min_zone_membership_for_disappearance <= 1.0):
            raise ValueError("min_zone_membership_for_disappearance must be between 0.0 and 1.0.")


@dataclass(slots=True)
class TrackState:
    track_id: int
    last_frame_index: int
    last_timestamp: Timestamp
    last_bbox: BBox
    last_nx: float
    last_ny: float
    smoothed_nx: float
    smoothed_ny: float
    seen_count: int = 0
    active_candidate: bool = False
    inside_latched: bool = False
    observed_outside_zone: bool = False
    consecutive_inside: int = 0
    max_consecutive_inside: int = 0
    consecutive_outside: int = 0
    entry_frame_index: int = -1
    entry_timestamp: Timestamp | None = None
    entry_bbox: BBox | None = None
    entry_nx: float = 0.0
    entry_ny: float = 0.0
    last_inside_frame: int = -1
    last_inside_timestamp: Timestamp | None = None
    last_inside_bbox: BBox | None = None
    last_inside_nx: float = 0.0
    last_inside_ny: float = 0.0
    max_zone_membership: float = 0.0
    cooldown_until_frame: int = -1
    last_detection_frame: int = -1_000_000_000
    rearm_allowed: bool = True


class PickupDetector:
    def __init__(
        self,
        config: PickupDetectorConfig,
        logger: logging.Logger | None = None,
    ) -> None:
        self._config = config
        self._states: dict[int, TrackState] = {}
        self._logger = logger or logging.getLogger(self.__class__.__name__)
        self._debug = config.debug
        self._inv_frame_width = 1.0 / float(config.frame_width)
        self._inv_frame_height = 1.0 / float(config.frame_height)
        self._last_completed_frame = -1

    @property
    def config(self) -> PickupDetectorConfig:
        return self._config

    def update(
        self,
        track_id: int,
        bbox: BBox,
        frame_index: int,
        timestamp: Timestamp,
    ) -> tuple[PickupEvent, ...]:
        self._validate_bbox(bbox)
        events = list(self._sweep_completed_frames(frame_index - 1))

        nx, ny = self._normalize_bottom_center(bbox)
        state = self._states.get(track_id)
        if state is None:
            state = TrackState(
                track_id=track_id,
                last_frame_index=frame_index,
                last_timestamp=timestamp,
                last_bbox=bbox,
                last_nx=nx,
                last_ny=ny,
                smoothed_nx=nx,
                smoothed_ny=ny,
            )
            self._states[track_id] = state
        elif frame_index <= state.last_frame_index:
            self._log_debug(
                "Ignoring stale or duplicate update for track=%s frame=%s last_frame=%s",
                track_id,
                frame_index,
                state.last_frame_index,
            )
            return tuple(events)

        frame_gap = frame_index - state.last_frame_index
        continuity_ok = state.seen_count == 0 or frame_gap <= self._config.max_frame_gap

        if continuity_ok:
            alpha = self._config.smoothing_alpha
            state.smoothed_nx = alpha * nx + (1.0 - alpha) * state.smoothed_nx
            state.smoothed_ny = alpha * ny + (1.0 - alpha) * state.smoothed_ny
        else:
            # When tracking gaps become large, old in-zone evidence becomes unreliable.
            self._reset_zone_path(state, keep_inside_latched=False, keep_last_inside=False)
            state.smoothed_nx = nx
            state.smoothed_ny = ny

        if state.inside_latched:
            inside_now = self._config.zone.contains(
                state.smoothed_nx,
                state.smoothed_ny,
                padding=self._config.border_tolerance,
            )
        else:
            inside_now = self._config.zone.contains(nx, ny)

        if inside_now:
            entering_now = not state.inside_latched
            entry_membership = self._config.zone.membership_strength(nx, ny)
            state.inside_latched = True
            state.consecutive_outside = 0

            if entering_now:
                if (
                    self._can_arm_candidate(state, frame_index)
                    and entry_membership >= self._config.min_zone_membership_to_arm
                ):
                    self._arm_candidate(state, bbox, frame_index, timestamp, nx, ny)
                else:
                    self._log_debug(
                        "Track=%s entered zone but detector is not armed (outside_seen=%s cooldown_until=%s rearm=%s membership=%.3f)",
                        track_id,
                        state.observed_outside_zone,
                        state.cooldown_until_frame,
                        state.rearm_allowed,
                        entry_membership,
                    )

            if state.active_candidate:
                if entering_now or not continuity_ok:
                    state.consecutive_inside = 1
                else:
                    state.consecutive_inside += 1
                state.max_consecutive_inside = max(state.max_consecutive_inside, state.consecutive_inside)
                state.max_zone_membership = max(state.max_zone_membership, entry_membership)
                state.last_inside_frame = frame_index
                state.last_inside_timestamp = timestamp
                state.last_inside_bbox = bbox
                state.last_inside_nx = nx
                state.last_inside_ny = ny

                if state.consecutive_inside >= self._config.min_consecutive_frames:
                    event = self._build_event(
                        state=state,
                        reason="consecutive_inside",
                        frame_index=frame_index,
                        timestamp=timestamp,
                        bbox=bbox,
                        nx=nx,
                        ny=ny,
                    )
                    self._seal_detection(state, detection_frame_index=frame_index)
                    events.append(event)
                    self._log_debug(
                        "Confirmed pickup by consecutive frames for track=%s frame=%s confidence=%.3f",
                        track_id,
                        frame_index,
                        event.confidence,
                    )
        else:
            state.observed_outside_zone = True
            if state.inside_latched or state.active_candidate:
                state.consecutive_outside += 1 if continuity_ok else self._config.outside_grace_frames + 1
                if state.consecutive_outside > self._config.outside_grace_frames:
                    state.inside_latched = False
                    if frame_index >= state.cooldown_until_frame:
                        state.rearm_allowed = True
                    self._reset_zone_path(state, keep_inside_latched=False, keep_last_inside=False)

        state.last_frame_index = frame_index
        state.last_timestamp = timestamp
        state.last_bbox = bbox
        state.last_nx = nx
        state.last_ny = ny
        state.seen_count += 1
        return tuple(events)

    def flush(self, frame_index: int, timestamp: Timestamp) -> tuple[PickupEvent, ...]:
        _ = timestamp
        return self._sweep_completed_frames(frame_index)

    def visualize_frame(
        self,
        frame: Any,
        events: Sequence[PickupEvent] = (),
    ) -> Any:
        try:
            import cv2
        except ImportError as exc:  # pragma: no cover - optional dependency path
            raise RuntimeError("OpenCV is required for visualize_frame().") from exc

        frame_height, frame_width = frame.shape[:2]
        zone_x1, zone_y1, zone_x2, zone_y2 = self._config.zone.as_pixels(frame_width, frame_height)

        cv2.rectangle(frame, (zone_x1, zone_y1), (zone_x2, zone_y2), (0, 255, 255), 2)
        cv2.putText(
            frame,
            "pickup-zone",
            (zone_x1, max(20, zone_y1 - 8)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (0, 255, 255),
            2,
            cv2.LINE_AA,
        )

        for state in self._states.values():
            px = int(state.last_nx * frame_width)
            py = int(state.last_ny * frame_height)
            color = (180, 180, 180)
            if state.active_candidate:
                color = (0, 255, 255)
            elif state.inside_latched:
                color = (0, 200, 0)

            cv2.circle(frame, (px, py), 4, color, -1)
            cv2.putText(
                frame,
                str(state.track_id),
                (px + 6, max(20, py - 6)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.45,
                color,
                1,
                cv2.LINE_AA,
            )

        for event in events:
            x1, y1, x2, y2 = (int(value) for value in event.bbox)
            cv2.rectangle(frame, (x1, y1), (x2, y2), (0, 64, 255), 2)
            cv2.putText(
                frame,
                f"pickup {event.track_id} {event.confidence:.2f}",
                (x1, max(20, y1 - 8)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                (0, 64, 255),
                2,
                cv2.LINE_AA,
            )

        return frame

    def active_track_count(self) -> int:
        return len(self._states)

    def _normalize_bottom_center(self, bbox: BBox) -> tuple[float, float]:
        x1, _, x2, y2 = bbox
        bottom_x = (x1 + x2) * 0.5
        nx = min(max(bottom_x * self._inv_frame_width, 0.0), 1.0)
        ny = min(max(y2 * self._inv_frame_height, 0.0), 1.0)
        return nx, ny

    def _validate_bbox(self, bbox: BBox) -> None:
        x1, y1, x2, y2 = bbox
        if x2 <= x1 or y2 <= y1:
            raise ValueError(f"Invalid bbox with non-positive area: {bbox!r}")

    def _can_arm_candidate(self, state: TrackState, frame_index: int) -> bool:
        if not state.rearm_allowed and frame_index >= state.cooldown_until_frame and not state.inside_latched:
            state.rearm_allowed = True
        if frame_index < state.cooldown_until_frame or not state.rearm_allowed:
            return False
        if self._config.allow_initial_inside_candidate:
            return True
        return state.observed_outside_zone

    def _arm_candidate(
        self,
        state: TrackState,
        bbox: BBox,
        frame_index: int,
        timestamp: Timestamp,
        nx: float,
        ny: float,
    ) -> None:
        state.active_candidate = True
        state.consecutive_inside = 0
        state.max_consecutive_inside = 0
        state.consecutive_outside = 0
        state.entry_frame_index = frame_index
        state.entry_timestamp = timestamp
        state.entry_bbox = bbox
        state.entry_nx = nx
        state.entry_ny = ny
        state.last_inside_frame = -1
        state.last_inside_timestamp = None
        state.last_inside_bbox = None
        state.last_inside_nx = 0.0
        state.last_inside_ny = 0.0
        state.max_zone_membership = 0.0
        self._log_debug("Armed pickup candidate for track=%s at frame=%s", state.track_id, frame_index)

    def _reset_zone_path(
        self,
        state: TrackState,
        *,
        keep_inside_latched: bool,
        keep_last_inside: bool,
    ) -> None:
        state.active_candidate = False
        state.consecutive_inside = 0
        state.max_consecutive_inside = 0
        state.consecutive_outside = 0
        state.entry_frame_index = -1
        state.entry_timestamp = None
        state.entry_bbox = None
        state.entry_nx = 0.0
        state.entry_ny = 0.0
        if not keep_inside_latched:
            state.inside_latched = False
        if not keep_last_inside:
            state.last_inside_frame = -1
            state.last_inside_timestamp = None
            state.last_inside_bbox = None
            state.last_inside_nx = 0.0
            state.last_inside_ny = 0.0
            state.max_zone_membership = 0.0

    def _seal_detection(self, state: TrackState, detection_frame_index: int) -> None:
        state.last_detection_frame = detection_frame_index
        state.cooldown_until_frame = detection_frame_index + self._config.cooldown_frames
        state.rearm_allowed = False
        # Keep the inside latch until the track truly exits; that prevents duplicate triggers
        # while the same object is still sitting in the pickup zone.
        self._reset_zone_path(state, keep_inside_latched=True, keep_last_inside=True)

    def _sweep_completed_frames(self, completed_frame_index: int) -> tuple[PickupEvent, ...]:
        if completed_frame_index <= self._last_completed_frame:
            return ()

        self._last_completed_frame = completed_frame_index
        events: list[PickupEvent] = []
        expired_track_ids: list[int] = []

        for track_id, state in self._states.items():
            missed_frames = completed_frame_index - state.last_frame_index
            if missed_frames >= self._config.disappearance_timeout_frames:
                if (
                    state.active_candidate
                    and state.last_inside_bbox is not None
                    and state.last_inside_timestamp is not None
                    and state.max_zone_membership >= self._config.min_zone_membership_for_disappearance
                    and state.last_inside_frame >= state.last_frame_index - self._config.outside_grace_frames
                ):
                    event = self._build_event(
                        state=state,
                        reason="disappeared_after_zone_entry",
                        frame_index=state.last_inside_frame,
                        timestamp=state.last_inside_timestamp,
                        bbox=state.last_inside_bbox,
                        nx=state.last_inside_nx,
                        ny=state.last_inside_ny,
                    )
                    self._seal_detection(state, detection_frame_index=state.last_inside_frame)
                    events.append(event)
                    self._log_debug(
                        "Confirmed pickup by disappearance for track=%s last_inside_frame=%s confidence=%.3f",
                        track_id,
                        state.last_inside_frame,
                        event.confidence,
                    )

            if completed_frame_index - state.last_frame_index >= self._config.track_expiry_frames:
                expired_track_ids.append(track_id)

        for track_id in expired_track_ids:
            del self._states[track_id]

        return tuple(events)

    def _build_event(
        self,
        state: TrackState,
        reason: DetectionReason,
        frame_index: int,
        timestamp: Timestamp,
        bbox: BBox,
        nx: float,
        ny: float,
    ) -> PickupEvent:
        evidence_score = min(
            1.0,
            state.max_consecutive_inside / float(max(self._config.min_consecutive_frames, 1)),
        )
        zone_score = max(self._config.zone.membership_strength(nx, ny), state.max_zone_membership)
        base = 0.66 if reason == "consecutive_inside" else 0.56
        confidence = min(0.99, base + 0.19 * evidence_score + 0.15 * zone_score)
        return PickupEvent(
            track_id=state.track_id,
            timestamp=timestamp,
            frame_index=frame_index,
            confidence=confidence,
            bbox=bbox,
            normalized_bottom_center=(nx, ny),
            reason=reason,
        )

    def _log_debug(self, message: str, *args: object) -> None:
        if self._debug and self._logger.isEnabledFor(logging.DEBUG):
            self._logger.debug(message, *args)


def bbox_from_normalized_bottom_center(
    nx: float,
    ny: float,
    *,
    frame_width: int,
    frame_height: int,
    box_width_px: int = 92,
    box_height_px: int = 142,
) -> BBox:
    bottom_x = nx * frame_width
    bottom_y = ny * frame_height
    half_width = box_width_px * 0.5
    x1 = max(0.0, bottom_x - half_width)
    x2 = min(float(frame_width), bottom_x + half_width)
    y2 = min(float(frame_height), bottom_y)
    y1 = max(0.0, y2 - box_height_px)
    return x1, y1, x2, y2


def load_track_records_from_json(json_path: str | Path) -> list[TrackBoxRecord]:
    path = Path(json_path)
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    records: list[TrackBoxRecord] = []

    if isinstance(payload, dict):
        if "tracks" in payload:
            _append_track_container_records(payload["tracks"], records)
        elif "frames" in payload:
            _append_frame_container_records(payload["frames"], records)
        elif "objects" in payload:
            _append_object_map_records(payload, records)
        else:
            for key in ("records", "detections", "boxes", "items"):
                if key in payload:
                    _append_flat_records(payload[key], records)
                    break
            else:
                raise ValueError(
                    "Unsupported JSON format. Expected one of: "
                    "{'tracks': [...]}, {'frames': [...]}, or a flat record list."
                )
    elif isinstance(payload, list):
        if not payload:
            return records
        first = payload[0]
        if not isinstance(first, dict):
            raise ValueError("Unsupported JSON format. Top-level list must contain objects.")
        if "boxes" in first or "observations" in first:
            _append_track_container_records(payload, records)
        elif "tracks" in first:
            _append_frame_container_records(payload, records)
        else:
            _append_flat_records(payload, records)
    else:
        raise ValueError("Unsupported JSON format. Top-level JSON must be an object or list.")

    records.sort(key=lambda item: (item.frame_index, item.track_id))
    return records


def run_detector_on_records(
    records: Sequence[TrackBoxRecord],
    detector: PickupDetector,
) -> tuple[PickupEvent, ...]:
    if not records:
        return ()

    events: list[PickupEvent] = []
    last_frame_index: int | None = None
    last_timestamp: Timestamp | None = None

    for record in records:
        if last_frame_index is not None and record.frame_index > last_frame_index + 1:
            for missing_frame in range(last_frame_index + 1, record.frame_index):
                flush_timestamp = last_timestamp if last_timestamp is not None else record.timestamp
                events.extend(detector.flush(missing_frame, flush_timestamp))

        events.extend(
            detector.update(
                track_id=record.track_id,
                bbox=record.bbox,
                frame_index=record.frame_index,
                timestamp=record.timestamp,
            )
        )
        last_frame_index = record.frame_index
        last_timestamp = record.timestamp

    if last_frame_index is not None and last_timestamp is not None:
        final_frame = last_frame_index + detector.config.disappearance_timeout_frames
        events.extend(detector.flush(final_frame, last_timestamp))

    return tuple(events)


def event_to_dict(event: PickupEvent) -> dict[str, Any]:
    return {
        "track_id": event.track_id,
        "timestamp": _timestamp_to_json(event.timestamp),
        "frame_index": event.frame_index,
        "confidence": round(event.confidence, 6),
        "bbox": list(event.bbox),
        "normalized_bottom_center": list(event.normalized_bottom_center),
        "reason": event.reason,
    }


def build_rich_report(
    *,
    json_path: str | Path,
    records: Sequence[TrackBoxRecord],
    events: Sequence[PickupEvent],
    detector: PickupDetector,
    simple_zone_hit: bool,
) -> dict[str, Any]:
    config = detector.config
    zone_pixels = config.zone.as_pixels(config.frame_width, config.frame_height)
    zone_payload = {
        "normalized": {
            "x_min": config.zone.x_min,
            "x_max": config.zone.x_max,
            "y_min": config.zone.y_min,
            "y_max": config.zone.y_max,
        },
        "pixels": {
            "x_min": zone_pixels[0],
            "y_min": zone_pixels[1],
            "x_max": zone_pixels[2],
            "y_max": zone_pixels[3],
        },
    }

    per_track_record_summary: dict[int, dict[str, Any]] = {}
    for record in records:
        summary = per_track_record_summary.get(record.track_id)
        if summary is None:
            per_track_record_summary[record.track_id] = {
                "track_id": record.track_id,
                "first_frame_index": record.frame_index,
                "last_frame_index": record.frame_index,
                "first_timestamp": record.timestamp,
                "last_timestamp": record.timestamp,
                "box_count": 1,
            }
            continue

        summary["last_frame_index"] = record.frame_index
        summary["last_timestamp"] = record.timestamp
        summary["box_count"] += 1

    event_counts_by_track: dict[int, int] = {}
    events_payload: list[dict[str, Any]] = []
    first_pickup_per_track: list[dict[str, Any]] = []

    for event in events:
        event_index_for_track = event_counts_by_track.get(event.track_id, 0) + 1
        event_counts_by_track[event.track_id] = event_index_for_track

        nx, ny = event.normalized_bottom_center
        event_payload = event_to_dict(event)
        event_payload["bottom_center_px"] = [
            round(nx * config.frame_width, 6),
            round(ny * config.frame_height, 6),
        ]
        event_payload["zone"] = zone_payload
        event_payload["event_index_for_track"] = event_index_for_track
        event_payload["is_reentry"] = event_index_for_track > 1
        events_payload.append(event_payload)

        if event_index_for_track == 1:
            first_pickup_per_track.append(event_payload.copy())

    track_summaries: list[dict[str, Any]] = []
    for track_id in sorted(per_track_record_summary):
        base = per_track_record_summary[track_id]
        related_events = [event for event in events if event.track_id == track_id]
        first_event = related_events[0] if related_events else None
        last_event = related_events[-1] if related_events else None

        track_summaries.append(
            {
                "track_id": track_id,
                "first_frame_index": base["first_frame_index"],
                "last_frame_index": base["last_frame_index"],
                "first_timestamp": _timestamp_to_json(base["first_timestamp"]),
                "last_timestamp": _timestamp_to_json(base["last_timestamp"]),
                "box_count": base["box_count"],
                "pickup_event_count": len(related_events),
                "first_pickup_frame_index": first_event.frame_index if first_event is not None else None,
                "last_pickup_frame_index": last_event.frame_index if last_event is not None else None,
                "first_pickup_timestamp": _timestamp_to_json(first_event.timestamp) if first_event is not None else None,
                "last_pickup_timestamp": _timestamp_to_json(last_event.timestamp) if last_event is not None else None,
                "first_pickup_reason": first_event.reason if first_event is not None else None,
                "reentry_count": max(len(related_events) - 1, 0),
            }
        )

    return {
        "input": {
            "json_path": str(json_path),
            "mode": "simple_zone_hit" if simple_zone_hit else "stateful_pickup_detector",
            "frame_width": config.frame_width,
            "frame_height": config.frame_height,
            "zone": zone_payload,
        },
        "thresholds": {
            "min_consecutive_frames": config.min_consecutive_frames,
            "disappearance_timeout_frames": config.disappearance_timeout_frames,
            "cooldown_frames": config.cooldown_frames,
            "outside_grace_frames": config.outside_grace_frames,
            "border_tolerance": config.border_tolerance,
            "smoothing_alpha": config.smoothing_alpha,
            "max_frame_gap": config.max_frame_gap,
            "track_expiry_frames": config.track_expiry_frames,
            "min_zone_membership_to_arm": config.min_zone_membership_to_arm,
            "min_zone_membership_for_disappearance": config.min_zone_membership_for_disappearance,
            "allow_initial_inside_candidate": config.allow_initial_inside_candidate,
        },
        "counts": {
            "track_box_records": len(records),
            "input_track_count": len(per_track_record_summary),
            "pickup_event_count": len(events_payload),
            "tracks_with_pickups": len(first_pickup_per_track),
        },
        "events": events_payload,
        "first_pickup_per_track": first_pickup_per_track,
        "track_summaries": track_summaries,
    }


def build_detector_from_cli_args(args: argparse.Namespace) -> PickupDetector:
    if args.simple_zone_hit:
        config = PickupDetectorConfig(
            frame_width=args.frame_width,
            frame_height=args.frame_height,
            zone=PickupZone(
                x_min=args.zone_x_min,
                x_max=args.zone_x_max,
                y_min=args.zone_y_min,
                y_max=args.zone_y_max,
            ),
            min_consecutive_frames=1,
            disappearance_timeout_frames=max(args.disappearance_timeout_frames, 1),
            cooldown_frames=args.cooldown_frames,
            outside_grace_frames=0,
            border_tolerance=0.0,
            smoothing_alpha=1.0,
            max_frame_gap=max(args.max_frame_gap, 1),
            track_expiry_frames=args.track_expiry_frames,
            min_zone_membership_to_arm=0.0,
            min_zone_membership_for_disappearance=1.0,
            allow_initial_inside_candidate=True,
            debug=args.debug,
        )
    else:
        config = PickupDetectorConfig(
            frame_width=args.frame_width,
            frame_height=args.frame_height,
            zone=PickupZone(
                x_min=args.zone_x_min,
                x_max=args.zone_x_max,
                y_min=args.zone_y_min,
                y_max=args.zone_y_max,
            ),
            min_consecutive_frames=args.min_consecutive_frames,
            disappearance_timeout_frames=args.disappearance_timeout_frames,
            cooldown_frames=args.cooldown_frames,
            outside_grace_frames=args.outside_grace_frames,
            border_tolerance=args.border_tolerance,
            smoothing_alpha=args.smoothing_alpha,
            max_frame_gap=args.max_frame_gap,
            track_expiry_frames=args.track_expiry_frames,
            min_zone_membership_to_arm=args.min_zone_membership_to_arm,
            min_zone_membership_for_disappearance=args.min_zone_membership_for_disappearance,
            allow_initial_inside_candidate=args.allow_initial_inside_candidate,
            debug=args.debug,
        )

    return PickupDetector(config=config)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run pickup-zone detection on SAM3 track JSON.")
    parser.add_argument("--json", dest="json_path", help="Path to track JSON file.")
    parser.add_argument("--output", dest="output_path", help="Optional path to write JSON output.")
    parser.add_argument("--frame-width", type=int, default=1280)
    parser.add_argument("--frame-height", type=int, default=720)
    parser.add_argument("--zone-x-min", type=float, default=0.35)
    parser.add_argument("--zone-x-max", type=float, default=0.65)
    parser.add_argument("--zone-y-min", type=float, default=0.65)
    parser.add_argument("--zone-y-max", type=float, default=1.0)
    parser.add_argument("--min-consecutive-frames", type=int, default=3)
    parser.add_argument("--disappearance-timeout-frames", type=int, default=2)
    parser.add_argument("--cooldown-frames", type=int, default=24)
    parser.add_argument("--outside-grace-frames", type=int, default=1)
    parser.add_argument("--border-tolerance", type=float, default=0.015)
    parser.add_argument("--smoothing-alpha", type=float, default=0.6)
    parser.add_argument("--max-frame-gap", type=int, default=2)
    parser.add_argument("--track-expiry-frames", type=int, default=120)
    parser.add_argument("--min-zone-membership-to-arm", type=float, default=0.1)
    parser.add_argument("--min-zone-membership-for-disappearance", type=float, default=0.2)
    parser.add_argument("--allow-initial-inside-candidate", action="store_true")
    parser.add_argument(
        "--simple-zone-hit",
        action="store_true",
        help="Match the exact instruction literally: emit a pickup when the bottom-center enters the zone.",
    )
    parser.add_argument(
        "--rich-output",
        action="store_true",
        help="Emit a richer JSON report with per-event context and per-track summaries.",
    )
    parser.add_argument("--debug", action="store_true")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    args = parse_args(argv)
    if not args.json_path:
        example_usage()
        return

    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    detector = build_detector_from_cli_args(args)
    records = load_track_records_from_json(args.json_path)
    events = run_detector_on_records(records, detector)
    if args.rich_output:
        payload: Any = build_rich_report(
            json_path=args.json_path,
            records=records,
            events=events,
            detector=detector,
            simple_zone_hit=args.simple_zone_hit,
        )
    else:
        payload = [event_to_dict(event) for event in events]

    rendered = json.dumps(payload, indent=2)
    if args.output_path:
        Path(args.output_path).write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)


def _append_flat_records(items: Any, output: list[TrackBoxRecord]) -> None:
    if not isinstance(items, list):
        raise ValueError("Flat record container must be a list.")
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Flat record entries must be objects.")
        output.append(
            TrackBoxRecord(
                track_id=int(_read_required(item, ("track_id", "id"))),
                frame_index=int(_read_required(item, ("frame_index", "frame", "frame_id"))),
                timestamp=_coerce_timestamp(_read_required(item, ("timestamp", "ts", "time"))),
                bbox=_coerce_bbox(_read_required(item, ("bbox", "box", "bounding_box"))),
            )
        )


def _append_track_container_records(items: Any, output: list[TrackBoxRecord]) -> None:
    if not isinstance(items, list):
        raise ValueError("Track container must be a list.")
    for track in items:
        if not isinstance(track, dict):
            raise ValueError("Track entries must be objects.")
        track_id = int(_read_required(track, ("track_id", "id")))
        boxes = _read_required(track, ("boxes", "observations", "detections"))
        if not isinstance(boxes, list):
            raise ValueError("Track boxes must be a list.")
        for box in boxes:
            if not isinstance(box, dict):
                raise ValueError("Track box entries must be objects.")
            output.append(
                TrackBoxRecord(
                    track_id=track_id,
                    frame_index=int(_read_required(box, ("frame_index", "frame", "frame_id"))),
                    timestamp=_coerce_timestamp(_read_required(box, ("timestamp", "ts", "time"))),
                    bbox=_coerce_bbox(_read_required(box, ("bbox", "box", "bounding_box"))),
                )
            )


def _append_frame_container_records(items: Any, output: list[TrackBoxRecord]) -> None:
    if not isinstance(items, list):
        raise ValueError("Frame container must be a list.")
    for frame in items:
        if not isinstance(frame, dict):
            raise ValueError("Frame entries must be objects.")
        frame_index = int(_read_required(frame, ("frame_index", "frame", "frame_id")))
        frame_timestamp = _coerce_timestamp(_read_required(frame, ("timestamp", "ts", "time")))
        tracks = _read_required(frame, ("tracks", "detections", "objects"))
        if not isinstance(tracks, list):
            raise ValueError("Frame tracks must be a list.")
        for track in tracks:
            if not isinstance(track, dict):
                raise ValueError("Frame track entries must be objects.")
            output.append(
                TrackBoxRecord(
                    track_id=int(_read_required(track, ("track_id", "id"))),
                    frame_index=frame_index,
                    timestamp=_coerce_timestamp(track.get("timestamp", frame_timestamp)),
                    bbox=_coerce_bbox(_read_required(track, ("bbox", "box", "bounding_box"))),
                )
            )


def _append_object_map_records(payload: dict[str, Any], output: list[TrackBoxRecord]) -> None:
    objects = payload.get("objects")
    if not isinstance(objects, dict):
        raise ValueError("Expected 'objects' to be a dictionary.")

    fps_value = payload.get("video_metadata", {}).get("fps")
    fps = float(fps_value) if fps_value is not None else None

    for object_key, obj in objects.items():
        if not isinstance(obj, dict):
            raise ValueError("Object entries must be objects.")

        raw_track_id = obj.get("object_id", object_key)
        track_id = int(raw_track_id)
        frames = obj.get("frames")
        if not isinstance(frames, dict):
            raise ValueError("Object 'frames' must be a dictionary.")

        for frame_key, frame_data in frames.items():
            if not isinstance(frame_data, dict):
                raise ValueError("Per-frame object data must be an object.")

            frame_index = int(frame_key)
            raw_timestamp = frame_data.get("timestamp")
            if raw_timestamp is None:
                if fps is None or fps <= 0.0:
                    raise ValueError("Missing timestamp and unusable fps in video_metadata.")
                timestamp: Timestamp = frame_index / fps
            else:
                timestamp = _coerce_timestamp(raw_timestamp)

            output.append(
                TrackBoxRecord(
                    track_id=track_id,
                    frame_index=frame_index,
                    timestamp=timestamp,
                    bbox=_coerce_bbox(_read_required(frame_data, ("bbox", "box", "bounding_box"))),
                )
            )


def _read_required(payload: dict[str, Any], keys: Sequence[str]) -> Any:
    for key in keys:
        if key in payload:
            return payload[key]
    raise ValueError(f"Missing required keys {tuple(keys)!r} in payload {payload!r}")


def _coerce_bbox(value: Any) -> BBox:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise ValueError(f"Expected bbox as [x1, y1, x2, y2], got {value!r}")
    x1, y1, x2, y2 = value
    return float(x1), float(y1), float(x2), float(y2)


def _coerce_timestamp(value: Any) -> Timestamp:
    if isinstance(value, datetime):
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        normalized = value.replace("Z", "+00:00")
        try:
            return datetime.fromisoformat(normalized)
        except ValueError:
            try:
                return float(value)
            except ValueError as exc:
                raise ValueError(f"Unsupported timestamp string: {value!r}") from exc
    raise ValueError(f"Unsupported timestamp value: {value!r}")


def _timestamp_to_json(value: Timestamp) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def simulate_track_input(
    frame_width: int,
    frame_height: int,
) -> Iterable[tuple[int, float, list[tuple[int, BBox]]]]:
    frames: dict[int, list[tuple[int, tuple[float, float]]]] = {
        0: [(101, (0.28, 0.61))],
        1: [(101, (0.32, 0.66)), (202, (0.71, 0.69))],
        2: [(101, (0.39, 0.73)), (202, (0.64, 0.73)), (303, (0.345, 0.68))],
        3: [(101, (0.46, 0.78)), (202, (0.61, 0.76)), (303, (0.338, 0.69))],
        4: [(101, (0.52, 0.82)), (303, (0.352, 0.67))],
        5: [(101, (0.53, 0.83)), (303, (0.341, 0.68))],
        6: [],
        7: [],
    }

    for frame_index in range(0, 8):
        detections: list[tuple[int, BBox]] = []
        for track_id, (nx, ny) in frames.get(frame_index, []):
            bbox = bbox_from_normalized_bottom_center(
                nx,
                ny,
                frame_width=frame_width,
                frame_height=frame_height,
            )
            detections.append((track_id, bbox))
        yield frame_index, frame_index / 10.0, detections


def example_usage() -> None:
    logging.basicConfig(level=logging.DEBUG, format="%(levelname)s %(name)s: %(message)s")

    config = PickupDetectorConfig(
        frame_width=1280,
        frame_height=720,
        zone=PickupZone(x_min=0.35, x_max=0.65, y_min=0.65, y_max=1.0),
        min_consecutive_frames=3,
        disappearance_timeout_frames=2,
        cooldown_frames=18,
        outside_grace_frames=1,
        border_tolerance=0.015,
        smoothing_alpha=0.65,
        max_frame_gap=2,
        track_expiry_frames=90,
        allow_initial_inside_candidate=False,
        debug=True,
    )

    detector = PickupDetector(config=config)

    print("Simulated pickup events:")
    last_frame_index = 0
    last_timestamp = 0.0

    for frame_index, timestamp, detections in simulate_track_input(
        frame_width=config.frame_width,
        frame_height=config.frame_height,
    ):
        last_frame_index = frame_index
        last_timestamp = timestamp

        if not detections:
            events = detector.flush(frame_index, timestamp)
        else:
            frame_events: list[PickupEvent] = []
            for track_id, bbox in detections:
                frame_events.extend(detector.update(track_id, bbox, frame_index, timestamp))
            events = tuple(frame_events)

        for event in events:
            print(
                f"track={event.track_id} frame={event.frame_index} "
                f"time={event.timestamp} reason={event.reason} "
                f"conf={event.confidence:.3f} bc={event.normalized_bottom_center}"
            )

    # End-of-stream flush to allow disappearance-based candidates to resolve.
    final_events = detector.flush(
        last_frame_index + config.disappearance_timeout_frames,
        last_timestamp + config.disappearance_timeout_frames / 10.0,
    )
    for event in final_events:
        print(
            f"track={event.track_id} frame={event.frame_index} "
            f"time={event.timestamp} reason={event.reason} "
            f"conf={event.confidence:.3f} bc={event.normalized_bottom_center}"
        )


if __name__ == "__main__":
    main()
