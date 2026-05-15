# Trajectory Stop Detection — Documentation

## Overview

`src/trajectory_stop_detection.py` identifies vehicle stops from GPS breadcrumb data using **DBSCAN spatio-temporal clustering**. It takes a UTM-projected trajectory DataFrame (produced by `geo_utils.convert_locations_to_dataframe`) and returns a list of stop events with centroid coordinates and durations.

The output is used by `request_videos` to determine the exact moment of service at a work order and compute the video clip window.

---

## Position in the System

```
geo_utils.convert_locations_to_dataframe()
  └──► DataFrame[timestamp, lat, lon, x, y]
           │
           └──► detect_stops_dbscan()          ← DBSCAN clustering
                     │
                     └──► filter_short_stops() ← remove brief pauses
                               │
                               └──► merge_nearby_stops() ← collapse adjacent clusters
                                         │
                                         └──► generate_stop_summary()
                                                   │
                                                   └──► find_closest_stop_to_work_order()
                                                             │
                                                             └──► service_point (lat, lon, time)
                                                                       │
                                                                       └──► video clip window
```

---

## Constants

| Constant | Default | Description |
|---|---|---|
| `MIN_STOP_DURATION_SECONDS` | `5` | Stops shorter than this are discarded as noise by `filter_short_stops` |
| `STOP_MERGE_GAP_SECONDS` | `10` | Stops separated by ≤ this gap are merged into one by `merge_nearby_stops` |
| `WORK_ORDER_MATCH_RADIUS_METERS` | `100` | Maximum distance from the work order address to the closest stop centroid |

---

## Pipeline

### Step 1 — `detect_stops_dbscan`

```python
def detect_stops_dbscan(
    df: pd.DataFrame,
    eps_meters: float,
    min_samples: int,
    temporal_weight: float,
) -> pd.DataFrame | None
```

Runs scikit-learn `DBSCAN` on a 3-dimensional feature space:

```
features = [x (meters), y (meters), (timestamp_seconds - t_min) × temporal_weight]
```

The `temporal_weight` compresses the time axis so that spatial proximity dominates. The default value `0.001` means 1 000 seconds of elapsed time equals 1 metre of spatial distance.

**Adds a `cluster` column to the DataFrame:**

| Value | Meaning |
|---|---|
| `-1` | Noise — point is part of a moving segment |
| `>= 0` | Cluster ID — point belongs to a stop |

Returns `None` if no clusters are found (all points classified as noise).

**Production defaults (from `request_videos`):**

| Parameter | Value |
|---|---|
| `eps_meters` | `10.0` |
| `min_samples` | `2` |
| `temporal_weight` | `0.001` |

---

### Step 2 — `filter_short_stops`

```python
def filter_short_stops(
    df: pd.DataFrame | None,
    min_duration_seconds: float = MIN_STOP_DURATION_SECONDS,
) -> pd.DataFrame | None
```

For each cluster, computes `duration = max(timestamp) - min(timestamp)`. Clusters shorter than `min_duration_seconds` are reassigned to `-1` (noise).

Removes brief GPS hesitations and traffic-light stops that are not genuine service events.

Returns `None` if the input is `None` or no stop clusters remain after filtering.

---

### Step 3 — `merge_nearby_stops`

```python
def merge_nearby_stops(
    df: pd.DataFrame | None,
    merge_gap_seconds: float = STOP_MERGE_GAP_SECONDS,
) -> pd.DataFrame | None
```

Merges clusters that are temporally adjacent using a union-find approach:

1. Builds an interval list `(start_time, end_time)` for each cluster.
2. Sorts intervals by `start_time`.
3. Two clusters are merged if they **overlap** in time, or the gap between them is ≤ `merge_gap_seconds`.
4. Within each merge group the **minimum cluster ID** becomes the canonical ID; all other IDs in the group are remapped to it.

Handles cases where a vehicle pauses briefly between two stops at the same location (e.g. driver gets out, walks back, gets in).

Returns `None` if the input is `None` or no stop clusters remain.

---

### Step 4 — `generate_stop_summary`

```python
def generate_stop_summary(df: pd.DataFrame | None) -> pd.DataFrame | None
```

Aggregates the clustered DataFrame into one row per stop.

**Output DataFrame columns:**

| Column | Type | Description |
|---|---|---|
| `stop_id` | `int` | Cluster ID |
| `start_time` | `float` | Unix timestamp (seconds) of the first point in the cluster |
| `end_time` | `float` | Unix timestamp (seconds) of the last point in the cluster |
| `avg_lat` | `float` | Mean latitude of all cluster points (WGS84) |
| `avg_lon` | `float` | Mean longitude of all cluster points (WGS84) |
| `duration_seconds` | `float` | `end_time - start_time` |
| `n_points` | `int` | Number of GPS breadcrumbs in the cluster |
| `work_order_id` | `None` | Reserved — always `None` here; populated downstream if needed |

Returns `None` if the input is `None` or there are no clusters after filtering noise (`cluster >= 0`).

---

### Step 5 — `find_closest_stop_to_work_order`

```python
def find_closest_stop_to_work_order(
    stop_summary_df: pd.DataFrame,
    location_lat: float,
    location_long: float,
    match_radius_meters: float = WORK_ORDER_MATCH_RADIUS_METERS,
) -> dict | None
```

Finds the stop centroid closest to the work order address using `haversine_distance`. Returns `None` if no stop falls within `match_radius_meters`.

**Return dict shape:**

```python
{
    "stop_id":          int,
    "start_time":       float,   # Unix seconds
    "end_time":         float,   # Unix seconds
    "avg_lat":          float,
    "avg_lon":          float,
    "duration_seconds": float,
    "n_points":         int,
    "work_order_id":    None,
    "distance_meters":  float,   # Haversine distance from WO address to stop centroid
}
```

The `start_time` of this dict is used as the service point timestamp. The video clip window is:

```
clip_start = start_time - PREROLL   (10 s)
clip_end   = start_time + POSTROLL  (47 s)
```

---

## Utility Functions

### `log_points_table`

```python
def log_points_table(label: str, df: pd.DataFrame, logger_instance=None)
```

Debug-only helper. Prints a numbered table of trajectory points with `lat`, `lon`, and `HH:MM:SS` timestamps to the logger at `DEBUG` level. No-ops if `DEBUG` is not enabled — safe to leave in production code.

### `analyze_clustering_quality`

```python
def analyze_clustering_quality(df: pd.DataFrame, eps_range: list = None)
```

Development/tuning utility. Runs DBSCAN across a range of `eps` values (default `[5, 10, 15, 20, 25, 30]` metres) and prints a table of cluster counts and point distributions to `stdout`. Not called in the production path.

---

## Full Pipeline Example

```python
from src.geo_utils import convert_locations_to_dataframe
from src.trajectory_stop_detection import (
    detect_stops_dbscan,
    filter_short_stops,
    merge_nearby_stops,
    generate_stop_summary,
    find_closest_stop_to_work_order,
)

df = convert_locations_to_dataframe(raw_locations)

clustered   = detect_stops_dbscan(df, eps_meters=10.0, min_samples=2, temporal_weight=0.001)
filtered    = filter_short_stops(clustered)
merged      = merge_nearby_stops(filtered)
summary_df  = generate_stop_summary(merged)

stop = find_closest_stop_to_work_order(summary_df, wo_lat, wo_lon)
if stop:
    service_time = stop["start_time"]
else:
    # fallback: use the GPS point closest to the work order address
    service_time = ...
```

---

## `None` Propagation

Every function in the pipeline accepts and returns `None` to represent "no stops found". This allows the pipeline to short-circuit cleanly:

```
detect_stops_dbscan → None
  → filter_short_stops(None) → None
      → merge_nearby_stops(None) → None
          → generate_stop_summary(None) → None
              → find_closest_stop_to_work_order(empty_df) → None
```

When `find_closest_stop_to_work_order` returns `None`, `request_videos` falls back to the GPS point geographically closest to the work order address.

---

## Dependencies

| Library | Purpose |
|---|---|
| `numpy` | `argmin`, column stacking for DBSCAN features |
| `pandas` | DataFrame operations throughout the pipeline |
| `sklearn.cluster.DBSCAN` | Core clustering algorithm |
| `src.geo_utils.haversine_distance` | Distance from work order to stop centroid |

---

## Related Documents

- [geo-utils.md](geo-utils.md) — Produces the input DataFrame (`convert_locations_to_dataframe`)
- [request-videos-service.md](request-videos-service.md) — Calls this pipeline; uses `start_time` to compute the video window
- [db.md](db.md) — `get_driver_locations()` supplies the raw GPS data
