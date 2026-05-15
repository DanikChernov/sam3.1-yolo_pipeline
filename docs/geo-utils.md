# Geo Utils — Documentation

## Overview

`src/geo_utils.py` provides geospatial utilities for the Vision Pipeline:

- Parsing PostGIS geometry strings from the database into `(lat, lon)` coordinates.
- Computing great-circle distances between GPS points (Haversine formula).
- Converting raw driver location records into a UTM-projected DataFrame suitable for DBSCAN stop detection.
- Visualising vehicle trajectories on an OpenStreetMap basemap (debug/scripts use only).

---

## Position in the System

```
hh_core.driver_location rows  (geo_location = EWKB hex string)
  └──► parse_geo_location_ewkb()
           │
           └──► convert_locations_to_dataframe()
                     │
                     ├── haversine_distance()  ──► geofence filtering in request_videos
                     │
                     └──► DataFrame[timestamp, lat, lon, x, y]
                               │
                               └──► trajectory_stop_detection.detect_stops_dbscan()

scripts/visualize_*.py / pubsub.py (debug)
  └──► visualize_trajectory()
```

---

## Constants

| Constant | Value | Description |
|---|---|---|
| `EARTH_RADIUS_METERS` | `6 371 000` | Used by Haversine formula |
| `EARTH_CIRCUMFERENCE_METERS` | `40 075 017` | Web Mercator equatorial circumference; used for auto zoom calculation |
| `TRAJECTORY_LABEL_INTERVAL_MINUTES` | `1` | Interval between time callouts drawn on trajectory plots |

---

## Function Reference

### `parse_geo_location_ewkb`

```python
def parse_geo_location_ewkb(ewkb_hex: str) -> tuple[float | None, float | None]
```

Parses a PostGIS **EWKB** (Extended Well-Known Binary) hex string into a `(lat, lon)` pair.

**Binary layout assumed:**

| Bytes | Content |
|---|---|
| 0 | Byte order (`<` = little-endian) |
| 1–4 | Geometry type |
| 5–8 | SRID |
| 9–16 | Longitude (double) |
| 17–24 | Latitude (double) |

Returns `(None, None)` if the input is `NaN`, empty, or malformed.

> Used internally by `convert_locations_to_dataframe`. Not typically called directly.

---

### `parse_geo_location_point`

```python
def parse_geo_location_point(geo_location_str: str) -> tuple[float | None, float | None]
```

Parses a **text** representation of a geometry point. Tries two formats in order:

1. **PostGIS WKT** — `POINT(lon lat)` or `POINT(lon lat)::geometry`
2. **Comma-separated** — `"lat,lon"` or `"lon,lat"` (auto-detects order: first value in `[-90, 90]` is treated as latitude)

Returns `(None, None)` if neither format matches.

> Fallback parser for non-EWKB geometry strings. `parse_geo_location_ewkb` is preferred for database values.

---

### `haversine_distance`

```python
def haversine_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float
```

Computes the **great-circle distance** between two WGS84 points using the Haversine formula.

**Returns:** distance in **meters**.

Used in `request_videos` to filter trajectory points within a geofence radius around each work order address.

**Example:**
```python
dist = haversine_distance(40.7128, -74.0060, 40.7580, -73.9855)
# → ~5 570 meters
```

---

### `convert_locations_to_dataframe`

```python
def convert_locations_to_dataframe(
    locations: List[Dict[str, Any]]
) -> pd.DataFrame
```

Converts a list of raw driver location dicts (from `db.get_driver_locations()`) into a UTM-projected DataFrame ready for DBSCAN stop detection.

**Input shape:**
```python
[
    {"geo_location": "<EWKB hex>", "location_timestamp": <int ms>},
    ...
]
```

**Processing steps:**
1. Parse each `geo_location` via `parse_geo_location_ewkb()` — skips rows where parsing fails.
2. Convert `location_timestamp` from **milliseconds** to **seconds** (float).
3. Sort by `timestamp` ascending.
4. Determine the UTM zone from the mean longitude: `zone = floor((mean_lon + 180) / 6) + 1`.
5. Select EPSG code: `32600 + zone` (Northern hemisphere) or `32700 + zone` (Southern hemisphere).
6. Project `(lat, lon)` → `(x, y)` in meters using `pyproj.Transformer` (WGS84 → UTM).

**Output DataFrame columns:**

| Column | Type | Description |
|---|---|---|
| `timestamp` | `float` | Unix timestamp in **seconds** |
| `lat` | `float` | WGS84 latitude |
| `lon` | `float` | WGS84 longitude |
| `x` | `float` | UTM easting in meters |
| `y` | `float` | UTM northing in meters |

Returns an empty DataFrame with the same columns if `locations` is empty or all rows fail to parse.

---

### `visualize_trajectory`

```python
def visualize_trajectory(
    df: pd.DataFrame,
    work_order_id: str,
    work_order_location: tuple[float, float],
    closest_stop: dict | None = None,
    show_plot: bool = False,
    save_plot: bool = True,
    extra_markers: list[dict] | None = None,
    address_markers: list[dict] | None = None,
    stop_markers: list[dict] | None = None,
    clustered_df: pd.DataFrame | None = None,
    title: str | None = None,
    subtitle: str | None = None,
) -> str | None
```

Renders a GPS trajectory on an **OpenStreetMap basemap** and optionally saves it to a PNG file. Used by visualisation scripts and for debug output during development — not called in the production Pub/Sub processing path.

**Parameters:**

| Parameter | Description |
|---|---|
| `df` | Trajectory DataFrame (`timestamp`, `lat`, `lon` required) |
| `work_order_id` | Used in the plot title and output filename |
| `work_order_location` | `(lat, lon)` of the work order address — plotted as a blue circle |
| `closest_stop` | Dict with `avg_lat` / `avg_lon` — plotted as a green cross |
| `show_plot` | If `True`, calls `plt.show()` (interactive; blocks execution) |
| `save_plot` | If `True`, saves to `trajectory_{work_order_id}.png` in the working directory |
| `extra_markers` | Additional `{lat, lon, label, color, markersize, annotation}` markers |
| `address_markers` | Address points plotted as goldenrod diamonds |
| `stop_markers` | Detected stop centroids with `{lat, lon, stop_id, start_time, duration_seconds}` — each stop gets a distinct colour from `tab10` |
| `clustered_df` | Full trajectory DataFrame with a `cluster` column — overlays stop-cluster points in matching colours |
| `title` / `subtitle` | Override plot title and subtitle |

**Zoom calculation:** auto-derived from data extent using `log2(EARTH_CIRCUMFERENCE_METERS / max_extent) + 2`, clamped to `[0, 19]`. Falls back to zoom 15 if the basemap request fails.

**Returns:** path to the saved PNG, or `None` if `save_plot=False` or the DataFrame is empty.

> `matplotlib` is imported lazily inside the function and forced to the `agg` (non-interactive) backend when `show_plot=False`, so importing `geo_utils` in a headless environment is safe.

---

## Coordinate Systems

| System | EPSG | Used for |
|---|---|---|
| WGS84 | `4326` | Raw GPS coordinates from providers and database |
| UTM (zone-specific) | `326xx` / `327xx` | Projected meter coordinates for DBSCAN distance calculations |
| Web Mercator | `3857` | Map rendering via `contextily` (visualisation only) |

---

## Dependencies

| Library | Purpose |
|---|---|
| `numpy` | Haversine trigonometry, UTM zone calculation |
| `pandas` | DataFrame construction and sorting |
| `pyproj` | WGS84 → UTM coordinate transformation |
| `struct` | Binary unpacking of PostGIS EWKB bytes |
| `matplotlib` *(lazy)* | Plot rendering (visualisation only) |
| `contextily` *(lazy)* | OpenStreetMap basemap tiles (visualisation only) |
| `geopandas` *(lazy)* | GeoDataFrame + CRS reprojection (visualisation only) |

Lazy imports (`matplotlib`, `contextily`, `geopandas`) are only loaded inside `visualize_trajectory()` and do not affect production startup time.

---

## Related Documents

- [data-models.md](data-models.md) — `DriverLocation` model whose `geo_location` field is parsed here
- [db.md](db.md) — `get_driver_locations()` returns the raw dicts consumed by `convert_locations_to_dataframe()`
- [trajectory-stop-detection.md](trajectory-stop-detection.md) — Consumes the DataFrame produced by `convert_locations_to_dataframe()`
- [interface-contract.md](interface-contract.md) — Fleet provider trajectory format contract
