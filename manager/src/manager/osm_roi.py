# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Convert OSM-derived line geometries into scene-local polygon ROIs.

Reuses the existing Region model and RegionSerializer to create DB objects.
Coordinates are transformed from LLA (lat/lng/alt) into the scene's local
meter coordinate system using the pre-computed trs_matrix.
"""

import logging
import math

from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple
import uuid

import numpy as np
from shapely import BufferCapStyle
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

from scene_common.earth_lla import convertLLAToECEF

from . import osm_query
from .models import Scene

logger = logging.getLogger(__name__)


class OsmRoiError(Exception):
  """Raised when OSM ROI creation cannot proceed."""


# Road width lookup table (meters) for buffering line geometries.
# Matches common OSM highway classifications.
ROAD_WIDTH_BY_TYPE_M = {
  "footway": 3.0,
  "path": 3.0,
  "cycleway": 4.0,
  "track": 4.0,
  "steps": 3.0,
  "platform": 5.0,
  "pedestrian": 5.0,
  "living_street": 5.0,
  "service": 4.0,
  "unclassified": 6.0,
  "residential": 6.0,
  "tertiary": 7.0,
  "secondary": 8.0,
  "primary": 10.0,
  "trunk": 12.0,
  "motorway": 14.0,
}
DEFAULT_ROAD_WIDTH_M = 4.0

# Human-readable labels for OSM way types
OSM_TYPE_LABELS = {
  "footway": "Walking Path",
  "path": "Pedestrian Path",
  "cycleway": "Bike Path",
  "track": "Track",
  "steps": "Steps",
  "platform": "Platform",
  "pedestrian": "Pedestrian Street",
  "living_street": "Living Street",
  "service": "Service Road",
  "unclassified": "Unclassified Road",
  "residential": "Residential Street",
  "tertiary": "Tertiary Road",
  "secondary": "Secondary Road",
  "primary": "Primary Road",
  "trunk": "Trunk Road",
  "motorway": "Motorway",
}

# Footway sub-type labels
FOOTWAY_TYPE_LABELS = {
  "sidewalk": "Sidewalk",
  "crossing": "Pedestrian Crossing",
  "alley": "Alley",
  "track": "Track",
}

# Road types where OSM 'lanes' tag reliably indicates vehicle-carriageway width;
# excludes path-like types, which aren't measured in lanes.
LANE_BASED_WIDTH_TYPES = frozenset(ROAD_WIDTH_BY_TYPE_M) - {
  "footway", "path", "cycleway", "track", "steps", "platform", "pedestrian",
}

# Safety cap on polygon point count after simplification.
MAX_POLYGON_POINTS = 200
STANDARD_LANE_WIDTH_M = 3.5  # meters per lane for road width estimation

TRS_MATRIX_NOT_READY_MSG = (
  "Scene geospatial calibration (trs_matrix) is not ready; "
  "enable output_lla and wait for the controller to publish it."
)


def lla_to_local_xy(
  trs_matrix: List[List[float]],
  lat: float,
  lng: float,
  alt: float = 0.0,
) -> Tuple[float, float]:
  """Convert LLA (lat/lng/alt) to scene-local (x, y) coordinates.

  Args:
    trs_matrix: 4x4 matrix from Scene.trs_matrix (local XYZ -> ECEF direction).
    lat: latitude in degrees.
    lng: longitude in degrees.
    alt: altitude in meters (default 0.0).

  Returns:
    (x, y) tuple in scene-local meters.

  Raises:
    OsmRoiError: if trs_matrix is None/falsy or invalid.
  """
  return _lla_to_local_xy_with_inverse(_invert_trs(trs_matrix), lat, lng, alt)


def _invert_trs(trs_matrix: List[List[float]]) -> np.ndarray:
  """Inverse of Scene.trs_matrix (ECEF -> local), computed once and reused per point."""
  if not trs_matrix:
    raise OsmRoiError(TRS_MATRIX_NOT_READY_MSG)
  try:
    return np.linalg.inv(np.array(trs_matrix, dtype=float))
  except (ValueError, np.linalg.LinAlgError, TypeError) as exc:
    raise OsmRoiError(f"Failed to convert LLA to local coordinates: {exc}")


def _lla_to_local_xy_with_inverse(
  trs_inv: np.ndarray, lat: float, lng: float, alt: float = 0.0,
) -> Tuple[float, float]:
  try:
    ecef = convertLLAToECEF([lat, lng, alt])
    local_homogeneous = trs_inv @ np.array([*ecef, 1.0])
    return float(local_homogeneous[0]), float(local_homogeneous[1])
  except (ValueError, TypeError) as exc:
    raise OsmRoiError(f"Failed to convert LLA to local coordinates: {exc}")


def _polygon_ring_coords(poly: Polygon) -> Optional[List[Tuple[float, float]]]:
  """Extract and truncate one buffered polygon's exterior ring.

  Returns None if the polygon is empty/degenerate (fewer than 3 distinct points).
  """
  if not isinstance(poly, Polygon) or poly.is_empty:
    return None

  # Extract exterior ring coordinates, omit closing duplicate
  exterior_coords = list(poly.exterior.coords)[:-1]

  # A valid ring needs at least 3 distinct points; skip degenerate slivers
  # (e.g. from a zero/near-zero buffer width) that would later fail to
  # round-trip through shapely's Polygon constructor.
  if len(exterior_coords) < 3:
    return None

  # Safety check: truncate if too many points
  if len(exterior_coords) > MAX_POLYGON_POINTS:
    logger.warning(
      f"Polygon has {len(exterior_coords)} points, exceeding "
      f"MAX_POLYGON_POINTS={MAX_POLYGON_POINTS}; truncating"
    )
    # Keep evenly-spaced subset using ceiling division to ensure result ≤ MAX_POLYGON_POINTS
    step = max(1, math.ceil(len(exterior_coords) / MAX_POLYGON_POINTS))
    exterior_coords = exterior_coords[::step]

  return exterior_coords


def line_to_polygons(
  local_coords: List[Tuple[float, float]],
  width_m: float,
) -> List[List[Tuple[float, float]]]:
  """Convert a line into polygon(s) by buffering.

  Args:
    local_coords: list of (x, y) tuples in scene-local meters.
    width_m: buffer width in meters.

  Returns:
    list of polygons, each a list of (x, y) tuples (exterior ring only,
    closing vertex omitted).
  """
  if len(local_coords) < 2:
    return []

  try:
    line = LineString(local_coords)
    # Use BufferCapStyle.flat to create flat ends on buffered line geometry
    buffered = line.buffer(width_m / 2, cap_style=BufferCapStyle.flat)
    simplified = buffered.simplify(0.1, preserve_topology=True)

    if simplified.geom_type == "Polygon":
      geoms = [simplified]
    elif simplified.geom_type == "MultiPolygon":
      geoms = simplified.geoms
    else:
      logger.warning(f"Unexpected geometry type after buffer: {simplified.geom_type}")
      return []

    return [
      coords for poly in geoms
      if (coords := _polygon_ring_coords(poly)) is not None
    ]

  except Exception as exc:
    logger.error(f"Error buffering line to polygon: {exc}")
    return []


def bbox_from_map_corners(
  map_corners_lla: Optional[List[List[float]]],
) -> Tuple[float, float, float, float]:
  """Derive an OSM query bounding box from the scene's saved map corners.

  Args:
    map_corners_lla: list of 4 [lat, lon, alt] corners (Scene.map_corners_lla).

  Returns:
    (south, west, north, east) bounding box in degrees.

  Raises:
    OsmRoiError: if map_corners_lla is not set or malformed.
  """
  if not map_corners_lla:
    raise OsmRoiError(
      "Scene has no map_corners_lla set; generate geospatial bounds "
      "(Generate Geospatial Bounds & Snapshot) before creating OSM ROIs."
    )

  try:
    lats = [float(corner[0]) for corner in map_corners_lla]
    lons = [float(corner[1]) for corner in map_corners_lla]
  except (IndexError, TypeError, ValueError) as exc:
    raise OsmRoiError(f"Invalid map_corners_lla: {exc}")

  # A min/max box across ±180° would span nearly the whole globe.
  if max(lons) - min(lons) > 180.0:
    raise OsmRoiError("Scenes crossing the antimeridian (±180° longitude) are not supported for OSM ROIs")

  return min(lats), min(lons), max(lats), max(lons)


def _width_from_tag(tags: Dict[str, Any]) -> Optional[float]:
  """Priority 1: explicit 'width' tag, if it resolves to a positive, finite meters value."""
  if "width" not in tags:
    return None
  try:
    width = float(tags["width"])
  except (ValueError, TypeError):
    return None
  return width if math.isfinite(width) and width > 0 else None


def _width_from_lanes(tags: Dict[str, Any], way_type: str) -> Optional[float]:
  """Priority 2: lanes count * standard lane width, for vehicle roads only."""
  if "lanes" not in tags or way_type not in LANE_BASED_WIDTH_TYPES:
    return None
  try:
    lanes = int(tags["lanes"])
    estimated_width = lanes * STANDARD_LANE_WIDTH_M
  except (ValueError, TypeError, OverflowError):
    return None
  return estimated_width if math.isfinite(estimated_width) and estimated_width > 0 else None


def _width_from_footway_subtype(tags: Dict[str, Any], way_type: str) -> Optional[float]:
  """Priority 3: footway sub-type specific widths (crossings/sidewalks are narrower)."""
  if way_type != "footway":
    return None
  footway_type = tags.get("footway", "").lower()
  if footway_type == "crossing":
    return 2.0  # crossings are narrow
  if footway_type == "sidewalk":
    return 1.8  # standard sidewalk narrower than generic footway
  return None


def get_width_m(tags: Dict[str, Any], way_type: str) -> float:
  """Extract road/path width from OSM tags with intelligent fallbacks.

  Priority order:
    1. Explicit 'width' tag (meters)
    2. 'lanes' count * standard lane width (for roads)
    3. Footway sub-type specific widths
    4. Road type default from ROAD_WIDTH_BY_TYPE_M
    5. DEFAULT_ROAD_WIDTH_M fallback

  Priorities 1 and 2 are only used if they resolve to a positive, finite
  width; a zero/negative/non-finite value (e.g. "width": "0" or "lanes": "0")
  falls through to the next priority instead of producing a degenerate
  (zero-area) buffer polygon downstream.

  Args:
    tags: OSM tags dict (e.g., {"width": "3.5", "lanes": "3"}).
    way_type: OSM highway type (e.g., "secondary", "footway").

  Returns:
    Width in meters.
  """
  if not isinstance(tags, dict):
    return ROAD_WIDTH_BY_TYPE_M.get(way_type, DEFAULT_ROAD_WIDTH_M)

  for width in (
    _width_from_tag(tags),
    _width_from_lanes(tags, way_type),
    _width_from_footway_subtype(tags, way_type),
  ):
    if width is not None:
      return width

  # Priority 4: type-based default
  return ROAD_WIDTH_BY_TYPE_M.get(way_type, DEFAULT_ROAD_WIDTH_M)


def build_roi_name(tags: Dict[str, Any], way_type: str, ordinal: int = 1) -> str:
  """Build a descriptive ROI name from OSM tags and type.

  Includes road name (if present) and sub-type (for footways). Named roads use
  their OSM name alone; the type label is only appended when there's no name.
  Examples:
    - "Ul. Grójecka"
    - "Sidewalk"
    - "Pedestrian Crossing"
    - "Bike Path-1"

  Args:
    tags: OSM tags dict.
    way_type: OSM highway type.
    ordinal: for de-duplication (1 for first, 2 for second, etc.).

  Returns:
    Human-readable name string.
  """
  if not isinstance(tags, dict):
    label = OSM_TYPE_LABELS.get(way_type, way_type)
    return label if ordinal == 1 else f"{label}-{ordinal}"

  # Start with base label
  base_label = OSM_TYPE_LABELS.get(way_type, way_type)

  # Override with footway sub-type if applicable
  if way_type == "footway":
    footway_type = tags.get("footway", "").lower()
    if footway_type in FOOTWAY_TYPE_LABELS:
      base_label = FOOTWAY_TYPE_LABELS[footway_type]

  # Prefer the road's own name; fall back to the type label when unnamed
  road_name = tags.get("name", "").strip()
  name = road_name if road_name else base_label

  # Handle duplicates
  if ordinal > 1:
    name += f"-{ordinal}"

  return name


def assign_names(previews: List[Dict[str, Any]]) -> None:
  """Assign human-readable names to preview ROIs, using full tag information.

  Mutates each preview dict in-place, adding a "name" key.
  Groups by (type, road_name) to handle multiple segments of the same road.

  Args:
    previews: list of preview dicts with "type", "tags" and "points" keys.
  """
  # Group by (way_type, road_name) for intelligent de-duplication
  by_group = defaultdict(list)
  for preview in previews:
    way_type = preview.get("type", "way")
    tags = preview.get("tags", {})
    road_name = tags.get("name", "") if isinstance(tags, dict) else ""
    group_key = (way_type, road_name)
    by_group[group_key].append(preview)

  # Assign names within each group
  for (way_type, road_name), items in by_group.items():
    for ordinal, preview in enumerate(items, start=1):
      tags = preview.get("tags", {})
      name = build_roi_name(tags, way_type, ordinal if len(items) > 1 else 1)
      preview["name"] = name


def assign_temp_uuid(previews: List[Dict[str, Any]]) -> None:
  """Assign temporary UUIDs to preview ROIs for frontend tracking.

  Mutates each preview dict in-place, adding a "uuid" key.
  The UUID links the drawn canvas ROI/DOM row back to this preview entry.

  Args:
    previews: list of preview dicts (already with "name", "type", "points").
  """
  for preview in previews:
    preview["uuid"] = str(uuid.uuid4())


def roi_overlaps_bounds(
  points: List[Tuple[float, float]], bounds: Dict[str, float]
) -> bool:
  """Whether a polygon actually intersects an axis-aligned selection rectangle."""
  selection = box(bounds["minX"], bounds["minY"], bounds["maxX"], bounds["maxY"])
  polygon = Polygon(points)
  if not polygon.is_valid:
    polygon = polygon.buffer(0)
  return polygon.intersects(selection)


def filter_by_bounds(
  previews: List[Dict[str, Any]], bounds: Dict[str, float]
) -> List[Dict[str, Any]]:
  """Keep previews that at least partially overlap bounds, full shape unmodified."""
  return [p for p in previews if roi_overlaps_bounds(p["points"], bounds)]


# Tripwires follow the shared edge between two broad region categories.
TRIPWIRE_CATEGORY_LABELS = {
  "road": "Road",
  "pedestrian": "Pedestrian",
  "bike": "Bike",
}
# OSM way types grouped into each tripwire category; unlisted types are excluded.
TRIPWIRE_CATEGORY_WAY_TYPES = {
  "road": ("motorway", "trunk", "primary", "secondary", "tertiary", "unclassified",
           "residential", "service", "living_street", "track"),
  "pedestrian": ("footway", "path", "pedestrian", "steps", "platform"),
  "bike": ("cycleway",),
}
_WAY_TYPE_TO_TRIPWIRE_CATEGORY = {
  way_type: category
  for category, way_types in TRIPWIRE_CATEGORY_WAY_TYPES.items()
  for way_type in way_types
}
MIN_TRIPWIRE_CATEGORIES = 2
# Gap between two categories that still counts as touching (OSM edges rarely meet exactly).
TRIPWIRE_ADJACENCY_TOL_M = 1.0
# Boundary fragments shorter than this are dropped as noise.
MIN_TRIPWIRE_LENGTH_M = 1.0
TRIPWIRE_SIMPLIFY_TOL_M = 0.1
TRIPWIRE_EDGE_TOL_M = 1e-6
# Offset used to probe which side of a tripwire faces the second category.
TRIPWIRE_ORIENT_PROBE_M = 0.5


def way_category(way_type: str) -> Optional[str]:
  """Tripwire category key for one OSM way type, or None if it is not grouped."""
  return _WAY_TYPE_TO_TRIPWIRE_CATEGORY.get(way_type)


def category_label(category: str) -> str:
  """Human-readable label for a tripwire category key."""
  return TRIPWIRE_CATEGORY_LABELS.get(category, category)


def normalize_tripwire_categories(categories: Any) -> Optional[List[str]]:
  """Validated, de-duplicated category list in request order, or None if invalid."""
  if not isinstance(categories, list) or not all(isinstance(c, str) for c in categories):
    return None
  unique = list(dict.fromkeys(categories))
  if len(unique) < MIN_TRIPWIRE_CATEGORIES:
    return None
  if any(c not in TRIPWIRE_CATEGORY_LABELS for c in unique):
    return None
  return unique


def _category_polygons(previews: List[Dict[str, Any]], category: str) -> List[Tuple[Polygon, str]]:
  """Valid, non-empty buffered polygons in one category, each paired with its ROI name."""
  named = []
  for preview in previews:
    if way_category(preview["type"]) != category:
      continue
    polygon = Polygon(preview["points"])
    if not polygon.is_valid:
      polygon = polygon.buffer(0)
    if not polygon.is_empty:
      named.append((polygon, preview["name"]))
  return named


def _union_of(named_polygons: List[Tuple[Polygon, str]]):
  """Union of the polygons in a named list, or None if the list is empty."""
  polygons = [polygon for polygon, _ in named_polygons]
  return unary_union(polygons) if polygons else None


def _line_parts(geometry) -> List[LineString]:
  """Flatten a shapely result into LineString parts; points and empties are dropped."""
  if geometry.is_empty:
    return []
  if geometry.geom_type == "LineString":
    return [geometry]
  if geometry.geom_type in ("MultiLineString", "GeometryCollection"):
    return [part for sub in geometry.geoms for part in _line_parts(sub)]
  return []


def _side_probes(line: LineString) -> Tuple[Point, Point]:
  """Points just off a tripwire's midpoint on its left and right sides."""
  (x0, y0), (x1, y1) = line.coords[0], line.coords[1]
  length = math.hypot(x1 - x0, y1 - y0)
  mid_x, mid_y = (x0 + x1) / 2, (y0 + y1) / 2
  if length == 0:
    return Point(mid_x, mid_y), Point(mid_x, mid_y)
  nx, ny = (y1 - y0) / length, -(x1 - x0) / length  # unit right-hand normal
  right = Point(mid_x + nx * TRIPWIRE_ORIENT_PROBE_M, mid_y + ny * TRIPWIRE_ORIENT_PROBE_M)
  left = Point(mid_x - nx * TRIPWIRE_ORIENT_PROBE_M, mid_y - ny * TRIPWIRE_ORIENT_PROBE_M)
  return left, right


def _orient_toward(line: LineString, target) -> LineString:
  """Orient a tripwire so its right-hand side faces target.

  Controller convention (Tripwire.lineCrosses): movement from the left side of
  a tripwire to its right side reports +1. With the second category on the
  right, a crossing from the first category into the second reports +1.
  """
  left, right = _side_probes(line)
  if target.distance(left) < target.distance(right):
    return LineString(list(line.coords)[::-1])
  return line


def _nearest_roi_name(point: Point, named_polygons: List[Tuple[Polygon, str]]) -> str:
  """Name of the polygon closest to point; the first one wins ties."""
  _, name = min(named_polygons, key=lambda item: item[0].distance(point))
  return name


def _pair_tripwires(
  first_polygons: List[Tuple[Polygon, str]],
  second_polygons: List[Tuple[Polygon, str]],
  first: str,
  second: str,
) -> List[Dict[str, Any]]:
  """Tripwires along the edge where the first category touches the second.

  Each tripwire is named "<first ROI> / <second ROI>" after the ROIs on its two sides.
  """
  first_union = _union_of(first_polygons)
  second_union = _union_of(second_polygons)
  if first_union is None or second_union is None:
    return []
  edge = first_union.boundary.intersection(second_union.buffer(TRIPWIRE_ADJACENCY_TOL_M))
  if edge.is_empty:
    return []
  # Split the edge wherever ROI outlines meet so each piece borders one pair of ROIs.
  outlines = unary_union([edge, *(polygon.boundary for polygon, _ in first_polygons + second_polygons)])
  parts = [piece for piece in _line_parts(outlines) if piece.distance(edge) < TRIPWIRE_EDGE_TOL_M]

  group = f"{category_label(first)} -> {category_label(second)}"
  tripwires = []
  for part in parts:
    # The controller and the scene editor model a tripwire as one straight segment,
    # so each segment of a polyline boundary becomes its own two-point tripwire.
    coords = list(part.simplify(TRIPWIRE_SIMPLIFY_TOL_M).coords)
    for start, end in zip(coords, coords[1:]):
      segment = LineString([start, end])
      if segment.length < MIN_TRIPWIRE_LENGTH_M:
        continue
      oriented = _orient_toward(segment, second_union)
      left, right = _side_probes(oriented)
      first_name = _nearest_roi_name(left, first_polygons)
      second_name = _nearest_roi_name(right, second_polygons)
      tripwires.append({
        "uuid": str(uuid.uuid4()),
        "group": group,
        "type": group,
        "name": f"{first_name} / {second_name}",
        "points": [[x, y] for x, y in oriented.coords],
      })
  return tripwires


def build_boundary_tripwires(
  previews: List[Dict[str, Any]], categories: List[str]
) -> List[Dict[str, Any]]:
  """Tripwires on the boundary between every ordered pair of categories.

  For a pair (A, B) the tripwire lies on A's edge touching B and is oriented so
  that crossing from A into B reports +1. Categories must already be validated.
  """
  named = {category: _category_polygons(previews, category) for category in categories}
  tripwires = []
  for index, first in enumerate(categories):
    for second in categories[index + 1:]:
      tripwires.extend(_pair_tripwires(named[first], named[second], first, second))
  _number_repeated_names(tripwires)
  return tripwires


def _number_repeated_names(tripwires: List[Dict[str, Any]]) -> None:
  """Append -2, -3, ... to repeated tripwire names, matching ROI de-duplication."""
  seen = defaultdict(int)
  for tripwire in tripwires:
    name = tripwire["name"]
    seen[name] += 1
    if seen[name] > 1:
      tripwire["name"] = f"{name}-{seen[name]}"


def tripwire_overlaps_bounds(points: List[Tuple[float, float]], bounds: Dict[str, float]) -> bool:
  """Whether a tripwire polyline intersects an axis-aligned selection rectangle."""
  selection = box(bounds["minX"], bounds["minY"], bounds["maxX"], bounds["maxY"])
  return LineString(points).intersects(selection)


def filter_tripwires_by_bounds(
  tripwires: List[Dict[str, Any]], bounds: Dict[str, float]
) -> List[Dict[str, Any]]:
  """Keep tripwires that at least partially overlap bounds, full shape unmodified."""
  return [t for t in tripwires if tripwire_overlaps_bounds(t["points"], bounds)]


def _cache_is_current(scene: Scene, current_bbox: List[float]) -> bool:
  """True if scene.osm_ways_cache has current-format tags and matches current_bbox."""
  return (
    scene.osm_ways_cache is not None
    and all(isinstance(way.get("tags"), dict) for way in scene.osm_ways_cache)
    and scene.osm_ways_cache_bbox == current_bbox
  )


def _get_or_fetch_ways(scene: Scene) -> List[Dict[str, Any]]:
  """Return OSM ways for the scene, using the cache when it's still valid for the current bbox."""
  if not scene.map_corners_lla:
    raise OsmRoiError(
      "Scene map corners (map_corners_lla) not set; cannot derive OSM query bounding box"
    )

  south, west, north, east = bbox_from_map_corners(scene.map_corners_lla)
  current_bbox = [south, west, north, east]

  if _cache_is_current(scene, current_bbox):
    return scene.osm_ways_cache

  ways = osm_query.query_osm_ways_geometry(south, west, north, east)
  scene.osm_ways_cache = ways
  scene.osm_ways_cache_bbox = current_bbox
  scene.save(update_fields=["osm_ways_cache", "osm_ways_cache_bbox"])
  return ways


def _way_local_coords(trs_inv, coords_lla) -> Optional[List[Tuple[float, float]]]:
  """Convert one way's LLA coords to local xy.

  Returns None (skip the whole way) if any coordinate fails to convert or if
  there were no coordinates to begin with, to avoid a partial/corrupted geometry.
  """
  local_coords = []
  for lat, lng in coords_lla:
    try:
      local_coords.append(_lla_to_local_xy_with_inverse(trs_inv, lat, lng, alt=0.0))
    except OsmRoiError as exc:
      logger.error(f"Failed to convert way coordinate [{lat}, {lng}]: {exc}")
      return None
  return local_coords or None


def _previews_for_way(way: Dict[str, Any], trs_inv) -> List[Dict[str, Any]]:
  """Build zero or more preview dicts for one OSM way; [] if coordinates can't convert."""
  way_type = way["type"]
  tags = way.get("tags", {})
  local_coords = _way_local_coords(trs_inv, way["coords"])
  if local_coords is None:
    return []

  width_m = get_width_m(tags, way_type)
  return [
    {"type": way_type, "points": polygon_points, "tags": tags, "width_m": width_m}
    for polygon_points in line_to_polygons(local_coords, width_m)
  ]


def build_roi_previews(scene: Scene) -> List[Dict[str, Any]]:
  """Fetch OSM ways, convert to local coordinates, buffer to polygons, name them, assign UUID.

  The bounding box is derived from the scene's saved map_corners_lla, so no
  per-call bbox input is needed. Raw OSM way geometries are cached on the
  scene (osm_ways_cache + osm_ways_cache_bbox) so repeated ROI generation doesn't
  re-hit the OSM API. The cache is automatically invalidated if map_corners_lla
  changes, ensuring previews always reflect the current map location.

  Args:
    scene: Scene object with trs_matrix and map_corners_lla populated.

  Returns:
    list of preview dicts: {"uuid": str, "type": str, "points": [[x,y],...],
                           "name": str, "tags": dict, "width_m": float}.

  Raises:
    OsmRoiError: if scene.trs_matrix/map_corners_lla is not ready or if OSM query fails.
  """
  if not scene.trs_matrix:
    raise OsmRoiError(TRS_MATRIX_NOT_READY_MSG)

  ways = _get_or_fetch_ways(scene)

  trs_inv = _invert_trs(scene.trs_matrix)
  previews = []
  for way in ways:
    previews.extend(_previews_for_way(way, trs_inv))

  # Assign names using full tag information for context
  assign_names(previews)

  # Assign temporary UUIDs for frontend tracking
  assign_temp_uuid(previews)

  logger.info(f"Built {len(previews)} ROI previews from {len(ways)} OSM ways")
  return previews


