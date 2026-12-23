# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Derive scene-local tripwires from the shared boundary between OSM-derived ROI categories.

Consumes the ROI previews built by osm_roi.build_roi_previews. A "category" is either a
preset key from TRIPWIRE_CATEGORIES (a named group of OSM way types) or a single raw OSM
way type such as "footway". Callers choose ordered pairs of categories; each pair gets
tripwires along the edge where its first category touches its second.
"""

import logging
import math
import re
import uuid

from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import linemerge, unary_union

from . import osm_query
from .models import Tripwire
from .osm_roi import OSM_TYPE_LABELS

logger = logging.getLogger(__name__)


class TripwireLimitError(Exception):
  """Raised when a preview would return more tripwires than the configured cap."""


# Presets are disjoint groups that together cover every non-node-only OSM highway value
# (plus footway sub-values), so each way type belongs to exactly one preset. Callers may still
# pass any single way type from KNOWN_WAY_TYPES as a raw category.
# Add a preset here and it appears in the UI checkbox list and the categories endpoint.
TRIPWIRE_CATEGORIES = {
  "road": {
    "label": "Road",
    "way_types": ("motorway", "trunk", "primary", "secondary", "tertiary", "unclassified",
                  "residential", "service", "living_street", "track", "road", "construction",
                  "proposed", "motorway_link", "trunk_link", "primary_link", "secondary_link",
                  "tertiary_link"),
  },
  "pedestrian": {
    "label": "Pedestrian",
    "way_types": ("footway", "path", "pedestrian", "steps", "platform", "corridor", "sidewalk",
                  "crossing", "traffic_island", "alley"),
  },
  "bike": {
    "label": "Bike",
    "way_types": ("cycleway",),
  },
  "other": {
    "label": "Other",
    "way_types": ("bridleway", "busway", "bus_guideway", "raceway", "escape", "via_ferrata",
                  "ladder", "elevator", "emergency_bay", "rest_area", "services"),
  },
}
TRIPWIRE_CATEGORY_LABELS = {key: spec["label"] for key, spec in TRIPWIRE_CATEGORIES.items()}
TRIPWIRE_CATEGORY_WAY_TYPES = {key: spec["way_types"] for key, spec in TRIPWIRE_CATEGORIES.items()}
KNOWN_WAY_TYPES = frozenset(t for way_types in TRIPWIRE_CATEGORY_WAY_TYPES.values() for t in way_types)

# Request bounds; entries are matched against fixed sets, never sent to ohsome.
MIN_TRIPWIRE_CATEGORIES = 2
MAX_TRIPWIRE_CATEGORIES = 12
MAX_TRIPWIRE_PAIRS = 32
MAX_CATEGORY_ENTRY_LENGTH = 40
_CATEGORY_ENTRY_RE = re.compile(r"^[a-z][a-z0-9_]*$")

MAX_TRIPWIRES_ENV_VAR = "OSM_MAX_TRIPWIRES"
DEFAULT_MAX_TRIPWIRES = 200
MAX_TRIPWIRES_LIMIT = 2000

TRIPWIRE_NAME_MAX_LENGTH = Tripwire._meta.get_field("name").max_length

# Heuristic to revisit: a fixed gap, in meters, between two categories that still counts as
# touching (OSM edges rarely meet exactly); a width-aware tolerance would be more precise.
TRIPWIRE_ADJACENCY_TOL_M = 1.0
# Boundary fragments shorter than this are dropped; must exceed the adjacency tolerance so the
# perpendicular fragments left at the ends of a shared edge never become tripwires.
MIN_TRIPWIRE_LENGTH_M = 1.5
# An end segment up to this long that turns about 90 degrees off its neighbor is a tolerance artifact.
TRIPWIRE_HOOK_MAX_M = 2 * TRIPWIRE_ADJACENCY_TOL_M
TRIPWIRE_HOOK_MAX_ABS_COS = math.cos(math.radians(45))
TRIPWIRE_SIMPLIFY_TOL_M = 0.1
# Offset used to probe which side of a tripwire faces the second category.
TRIPWIRE_ORIENT_PROBE_M = 0.5


def get_max_tripwires() -> int:
  """Tripwire cap per preview from the environment, falling back to the default if unset or invalid."""
  return osm_query.read_bounded_int_env(
    MAX_TRIPWIRES_ENV_VAR, DEFAULT_MAX_TRIPWIRES, MAX_TRIPWIRES_LIMIT)


def way_category(way_type: str) -> Optional[str]:
  """First preset category key holding one OSM way type, or None if no preset groups it."""
  for key, way_types in TRIPWIRE_CATEGORY_WAY_TYPES.items():
    if way_type in way_types:
      return key
  return None


def category_way_types(category: str) -> frozenset:
  """OSM way types a category stands for: a preset's group, or the raw way type itself."""
  if category in TRIPWIRE_CATEGORY_WAY_TYPES:
    return frozenset(TRIPWIRE_CATEGORY_WAY_TYPES[category])
  return frozenset((category,))


def category_label(category: str) -> str:
  """Human-readable label for a preset key or raw OSM way type."""
  if category in TRIPWIRE_CATEGORY_LABELS:
    return TRIPWIRE_CATEGORY_LABELS[category]
  return OSM_TYPE_LABELS.get(category) or category.replace("_", " ").title()


def _valid_category(entry: Any) -> bool:
  """True for a preset key, or a raw OSM way type of safe charset and length that OSM defines."""
  if not isinstance(entry, str) or len(entry) > MAX_CATEGORY_ENTRY_LENGTH:
    return False
  if not _CATEGORY_ENTRY_RE.match(entry):
    return False
  return entry in TRIPWIRE_CATEGORY_WAY_TYPES or entry in KNOWN_WAY_TYPES


def _valid_pair(first: str, second: str) -> bool:
  """A pair needs two categories that share no way type, or one polygon would sit on both sides."""
  return first != second and not (category_way_types(first) & category_way_types(second))


def normalize_tripwire_categories(categories: Any) -> Optional[List[str]]:
  """Validated, de-duplicated category list in request order, or None if invalid."""
  if not isinstance(categories, list) or len(categories) > MAX_TRIPWIRE_CATEGORIES:
    return None
  if not all(_valid_category(c) for c in categories):
    return None
  unique = list(dict.fromkeys(categories))
  if len(unique) < MIN_TRIPWIRE_CATEGORIES:
    return None
  if not all(_valid_pair(a, b) for index, a in enumerate(unique) for b in unique[index + 1:]):
    return None
  return unique


def normalize_tripwire_pairs(pairs: Any) -> Optional[List[Tuple[str, str]]]:
  """Validated, de-duplicated directed (first, second) pairs in request order, or None if invalid."""
  if not isinstance(pairs, list) or not 0 < len(pairs) <= MAX_TRIPWIRE_PAIRS:
    return None
  normalized = []
  for pair in pairs:
    if not isinstance(pair, (list, tuple)) or len(pair) != 2:
      return None
    first, second = pair
    if not (_valid_category(first) and _valid_category(second) and _valid_pair(first, second)):
      return None
    normalized.append((first, second))
  return list(dict.fromkeys(normalized))


def pairs_from_categories(categories: Sequence[str]) -> List[Tuple[str, str]]:
  """Every pair of categories, earlier before later in the given order."""
  return [(first, second)
          for index, first in enumerate(categories) for second in categories[index + 1:]]


def describe_categories() -> Dict[str, Any]:
  """Presets, accepted raw way types, and request limits, for API clients to discover."""
  return {
    "categories": [
      {"key": key, "label": spec["label"], "way_types": list(spec["way_types"])}
      for key, spec in TRIPWIRE_CATEGORIES.items()
    ],
    "way_types": sorted(KNOWN_WAY_TYPES),
    "limits": {
      "min_types": MIN_TRIPWIRE_CATEGORIES,
      "max_types": MAX_TRIPWIRE_CATEGORIES,
      "max_pairs": MAX_TRIPWIRE_PAIRS,
      "max_tripwires": get_max_tripwires(),
    },
  }


def _category_polygons(previews: List[Dict[str, Any]], category: str) -> List[Tuple[Polygon, str]]:
  """Valid, non-empty buffered polygons in one category, each paired with its ROI name."""
  way_types = category_way_types(category)
  named = []
  for preview in previews:
    if preview["type"] not in way_types:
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


def _closer_side(target, left: Point, right: Point) -> Optional[str]:
  """Which probe is nearer to target, or None if target is empty or the probes tie."""
  if target is None or target.is_empty:
    return None
  d_left, d_right = target.distance(left), target.distance(right)
  if math.isclose(d_left, d_right, abs_tol=1e-9):
    return None
  return "left" if d_left < d_right else "right"


def _orient_toward(line: LineString, second_only, first_only=None) -> LineString:
  """Orient a tripwire so its right-hand side faces the second category.

  Controller convention (Tripwire.lineCrosses): movement from the left side of a tripwire
  to its right side reports +1, so a crossing from the first category into the second
  reports +1. Where the categories overlap, both probes can sit inside the second
  category, so the sides are judged against the parts unique to each category:
    1. the right side is the one nearer second_only (second minus first);
    2. on a tie, the right side is the one farther from first_only (first minus second);
    3. on a further tie, the segment runs toward the lexicographically larger endpoint.
  The result never depends on category order or on polygon ring direction.
  """
  left, right = _side_probes(line)
  second_side = _closer_side(second_only, left, right)
  if second_side is None:
    first_side = _closer_side(first_only, left, right)
    if first_side is not None:
      second_side = "right" if first_side == "left" else "left"
  coords = list(line.coords)
  if second_side == "left" or (second_side is None and coords[0] > coords[-1]):
    return LineString(coords[::-1])
  return line


def _nearest_roi_name(point: Point, named_polygons: List[Tuple[Polygon, str]]) -> str:
  """Name of the polygon closest to point; the first one wins ties."""
  _, name = min(named_polygons, key=lambda item: item[0].distance(point))
  return name


def _is_hook(segment, neighbor) -> bool:
  """True if segment is short, shorter than its neighbor, and roughly perpendicular to it."""
  (ax, ay), (bx, by) = segment
  (cx, cy), (dx, dy) = neighbor
  length, neighbor_length = math.hypot(bx - ax, by - ay), math.hypot(dx - cx, dy - cy)
  if length == 0 or length >= neighbor_length or length > TRIPWIRE_HOOK_MAX_M:
    return False
  cos = ((bx - ax) * (dx - cx) + (by - ay) * (dy - cy)) / (length * neighbor_length)
  return abs(cos) < TRIPWIRE_HOOK_MAX_ABS_COS


def _contact_segments(coords: List[Tuple[float, float]]) -> List[Tuple[Tuple, Tuple]]:
  """Straight segments of one boundary polyline, minus tolerance artifacts and noise.

  The adjacency buffer lets the boundary run on a little past the end of a shared edge; those
  end segments are short and perpendicular to the edge, so they are dropped.
  """
  segments = list(zip(coords, coords[1:]))
  if len(segments) >= 2 and coords[0] != coords[-1]:
    hooks = {0 if _is_hook(segments[0], segments[1]) else None,
             len(segments) - 1 if _is_hook(segments[-1], segments[-2]) else None}
    segments = [s for index, s in enumerate(segments) if index not in hooks]
  return [s for s in segments if LineString(s).length >= MIN_TRIPWIRE_LENGTH_M]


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
  parts = _line_parts(edge)
  if len(parts) > 1:
    parts = _line_parts(linemerge(parts))

  second_only = second_union.difference(first_union)
  first_only = first_union.difference(second_union)
  group = f"{category_label(first)} -> {category_label(second)}"
  tripwires = []
  for part in parts:
    # The controller and the scene editor model a tripwire as one straight segment,
    # so each segment of a polyline boundary becomes its own two-point tripwire.
    for segment in _contact_segments(list(part.simplify(TRIPWIRE_SIMPLIFY_TOL_M).coords)):
      oriented = _orient_toward(LineString(segment), second_only, first_only)
      left, right = _side_probes(oriented)
      first_name = _nearest_roi_name(left, first_polygons)
      second_name = _nearest_roi_name(right, second_polygons)
      tripwires.append({
        "uuid": str(uuid.uuid4()),
        "group": group,
        "type": group,
        "name": f"{first_name} / {second_name}"[:TRIPWIRE_NAME_MAX_LENGTH],
        "points": [[x, y] for x, y in oriented.coords],
      })
  return tripwires


def build_pair_tripwires(
  previews: List[Dict[str, Any]],
  pairs: Sequence[Tuple[str, str]],
  bounds: Optional[Dict[str, float]] = None,
  reserved_names: Iterable[str] = (),
) -> List[Dict[str, Any]]:
  """Tripwires on the boundary of each directed (first, second) category pair.

  A tripwire lies on the first category's edge touching the second and is oriented so that
  crossing from the first into the second reports +1. Pairs must already be validated.
  When bounds is given, only tripwires overlapping it are kept. Names are unique within the
  batch and avoid reserved_names, such as the names of tripwires already in the scene.

  Raises:
    TripwireLimitError: if more tripwires than get_max_tripwires() result.
  """
  named = {c: _category_polygons(previews, c) for pair in pairs for c in pair}
  limit = get_max_tripwires()
  tripwires = []
  for first, second in pairs:
    found = _pair_tripwires(named[first], named[second], first, second)
    if bounds is not None:
      found = filter_tripwires_by_bounds(found, bounds)
    tripwires.extend(found)
    if len(tripwires) > limit:
      raise TripwireLimitError(f"Preview exceeds the limit of {limit} tripwires")
  _assign_unique_names(tripwires, reserved_names)
  return tripwires


def build_boundary_tripwires(
  previews: List[Dict[str, Any]],
  categories: List[str],
  bounds: Optional[Dict[str, float]] = None,
) -> List[Dict[str, Any]]:
  """Tripwires on the boundary between every pair of categories, earlier before later."""
  return build_pair_tripwires(previews, pairs_from_categories(categories), bounds)


def suffixed_name(name: str, number: int, max_length: int) -> str:
  """Return name with a -number suffix; the base is cut so the result fits max_length."""
  suffix = f"-{number}"
  return name[:max_length - len(suffix)] + suffix


def claim_name(name: str, taken: set, max_length: int, avoid: frozenset = frozenset()) -> str:
  """Return name if unused, else its first -N suffixed form that is free, and mark it taken."""
  if name not in taken:
    taken.add(name)
    return name
  number = 2
  candidate = suffixed_name(name, number, max_length)
  while candidate in taken or candidate in avoid:
    number += 1
    candidate = suffixed_name(name, number, max_length)
  taken.add(candidate)
  return candidate


def _assign_unique_names(tripwires: List[Dict[str, Any]], reserved_names: Iterable[str]) -> None:
  """Make names unique across the batch and reserved_names by numbering repeats with -N."""
  batch_names = frozenset(tripwire["name"] for tripwire in tripwires)
  taken = set(reserved_names)
  for tripwire in tripwires:
    tripwire["name"] = claim_name(
      tripwire["name"], taken, TRIPWIRE_NAME_MAX_LENGTH, avoid=batch_names)


def tripwire_overlaps_bounds(points: List[Tuple[float, float]], bounds: Dict[str, float]) -> bool:
  """Whether a tripwire polyline intersects an axis-aligned selection rectangle."""
  selection = box(bounds["minX"], bounds["minY"], bounds["maxX"], bounds["maxY"])
  return LineString(points).intersects(selection)


def filter_tripwires_by_bounds(
  tripwires: List[Dict[str, Any]], bounds: Dict[str, float]
) -> List[Dict[str, Any]]:
  """Keep tripwires that at least partially overlap bounds, full shape unmodified."""
  # Known limitation: bounds are in the rotated canvas frame, points here are not (map_bearing != 0).
  return [t for t in tripwires if tripwire_overlaps_bounds(t["points"], bounds)]
