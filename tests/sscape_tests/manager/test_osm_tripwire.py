# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Pure-function unit tests for OSM tripwire derivation (no DB needed)."""

import logging

import pytest
from shapely.geometry import LineString, Polygon

from manager import osm_roi, osm_tripwire

BOUNDS = {"minX": 0, "minY": 0, "maxX": 10, "maxY": 10}
LIMIT = osm_tripwire.TRIPWIRE_NAME_MAX_LENGTH
LONGEST_CATEGORIES = [
  "motorway", "footway", "cycleway", "bridleway", "busway", "corridor", "raceway", "services",
  "via_ferrata", "escape", "elevator", "construction",
]
assert len(LONGEST_CATEGORIES) == osm_tripwire.MAX_TRIPWIRE_CATEGORIES


def _square(x0, y0, x1, y1):
  return Polygon([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])


def _preview(way_type, name, x0, y0, x1, y1, reverse=False):
  ring = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
  return {"type": way_type, "name": name, "points": ring[::-1] if reverse else ring}


def _shape(tripwires):
  """Comparable form of tripwires that ignores their random uuids."""
  return sorted((t["name"], t["group"], tuple(map(tuple, t["points"]))) for t in tripwires)


# --- category and pair normalization -------------------------------------------------------


@pytest.mark.parametrize(
  ("categories", "expected"),
  [
    (["road", "pedestrian"], ["road", "pedestrian"]),
    (["pedestrian", "road", "bike"], ["pedestrian", "road", "bike"]),
    (["road", "road", "bike"], ["road", "bike"]),            # duplicates collapse
    (["footway", "residential"], ["footway", "residential"]),  # raw OSM way types
    (["road", "footway"], ["road", "footway"]),              # preset mixed with a raw type
    (["road", "bridleway"], ["road", "bridleway"]),         # raw type from the other preset
    (["pedestrian", "primary_link"], ["pedestrian", "primary_link"]),  # raw type from the road preset
    (LONGEST_CATEGORIES, LONGEST_CATEGORIES),                # longest allowed list
  ],
)
def test_normalize_tripwire_categories_accepts(categories, expected):
  assert osm_tripwire.normalize_tripwire_categories(categories) == expected


@pytest.mark.parametrize(
  "categories",
  [
    None,                           # missing
    "road",                         # not a list
    {"road": 1},                    # not a list
    [],                             # empty
    ["road"],                       # one entry
    ["road", "road"],               # duplicates collapse to one
    ["road", "boat"],               # unknown entry
    ["road", 5],                    # non-string
    ["road", None],                 # non-string
    ["road", ["bike"]],             # non-string
    ["road", "Bike"],               # bad charset: uppercase
    ["road", "bike path"],          # bad charset: space
    ["road", "bike;DROP"],          # bad charset: injection-like text
    ["road", "a" * 41],             # too long
    ["road", ""],                   # empty entry
    ["road", "residential"],        # raw type already inside the road preset
    ["road", "primary_link"],        # slip roads are part of the road preset
    ["road", "pedestrian"] + ["footway"] * 11,  # oversize list, even if duplicates
  ],
)
def test_normalize_tripwire_categories_rejects(categories):
  assert osm_tripwire.normalize_tripwire_categories(categories) is None


@pytest.mark.parametrize(
  ("pairs", "expected"),
  [
    ([["road", "pedestrian"]], [("road", "pedestrian")]),
    ([["pedestrian", "road"], ["road", "pedestrian"]], [("pedestrian", "road"), ("road", "pedestrian")]),
    ([["road", "bike"], ("road", "bike")], [("road", "bike")]),   # duplicate pairs collapse
    ([["footway", "residential"]], [("footway", "residential")]),
  ],
)
def test_normalize_tripwire_pairs_accepts(pairs, expected):
  assert osm_tripwire.normalize_tripwire_pairs(pairs) == expected


@pytest.mark.parametrize(
  "pairs",
  [
    None,
    "road",
    [],
    [["road"]],                            # one entry in a pair
    [["road", "bike", "pedestrian"]],      # too many entries in a pair
    [["road", "road"]],                    # same category on both sides
    [["road", "residential"]],             # overlapping way types
    [["road", "boat"]],                    # unknown entry
    [["road", 1]],                         # non-string
    [["road", "bike!"]],                   # bad charset
    ["road", "bike"],                      # entries are not pairs
    [["road", "bike"]] * 33,               # oversize
  ],
)
def test_normalize_tripwire_pairs_rejects(pairs):
  assert osm_tripwire.normalize_tripwire_pairs(pairs) is None


def test_category_helpers():
  pairs = osm_tripwire.pairs_from_categories(["road", "pedestrian", "bike"])

  assert pairs == [("road", "pedestrian"), ("road", "bike"), ("pedestrian", "bike")]
  assert osm_tripwire.category_label("road") == "Road"
  assert osm_tripwire.category_label("footway") == "Walking Path"
  assert osm_tripwire.category_label("bus_guideway") == "Bus Guideway"
  assert set(osm_tripwire.TRIPWIRE_CATEGORY_LABELS) == set(osm_tripwire.TRIPWIRE_CATEGORIES)
  assert osm_tripwire.way_category("cycleway") == "bike"
  assert osm_tripwire.way_category("bridleway") == "other"
  assert osm_tripwire.way_category("unknown_type") is None


def test_preset_groups_are_disjoint_and_cover_every_known_way_type():
  grouped = [t for way_types in osm_tripwire.TRIPWIRE_CATEGORY_WAY_TYPES.values() for t in way_types]

  assert len(grouped) == len(set(grouped))
  assert set(grouped) == set(osm_tripwire.KNOWN_WAY_TYPES)
  assert set(osm_roi.ROAD_WIDTH_BY_TYPE_M) <= set(grouped)
  assert set(osm_roi.OSM_TYPE_LABELS) <= set(grouped)
  assert set(osm_tripwire.KNOWN_WAY_TYPES) >= {"sidewalk", "crossing", "traffic_island", "alley"}


# --- tripwire cap ---------------------------------------------------------------------------


@pytest.mark.parametrize(
  ("raw", "expected"),
  [
    (None, osm_tripwire.DEFAULT_MAX_TRIPWIRES),
    ("", osm_tripwire.DEFAULT_MAX_TRIPWIRES),
    ("25", 25),
    (str(osm_tripwire.MAX_TRIPWIRES_LIMIT), osm_tripwire.MAX_TRIPWIRES_LIMIT),
    ("0", osm_tripwire.DEFAULT_MAX_TRIPWIRES),
    ("-5", osm_tripwire.DEFAULT_MAX_TRIPWIRES),
    (str(osm_tripwire.MAX_TRIPWIRES_LIMIT + 1), osm_tripwire.DEFAULT_MAX_TRIPWIRES),
    ("abc", osm_tripwire.DEFAULT_MAX_TRIPWIRES),
  ],
)
def test_get_max_tripwires(monkeypatch, caplog, raw, expected):
  if raw is None:
    monkeypatch.delenv(osm_tripwire.MAX_TRIPWIRES_ENV_VAR, raising=False)
  else:
    monkeypatch.setenv(osm_tripwire.MAX_TRIPWIRES_ENV_VAR, raw)

  with caplog.at_level(logging.WARNING):
    assert osm_tripwire.get_max_tripwires() == expected

  if raw == "abc":
    assert osm_tripwire.MAX_TRIPWIRES_ENV_VAR in caplog.text


@pytest.mark.parametrize(
  ("cap", "bounds", "expected"),
  [
    pytest.param("1", None, osm_tripwire.TripwireLimitError, id="over the cap"),
    pytest.param("2", None, ["Main St / East Walk", "Main St / West Walk"], id="exactly the cap"),
    pytest.param("1", {"minX": 0, "minY": 0, "maxX": 11, "maxY": 10}, ["Main St / West Walk"],
                 id="cap counts only tripwires kept by bounds"),
  ],
)
def test_tripwire_cap(monkeypatch, cap, bounds, expected):
  monkeypatch.setenv(osm_tripwire.MAX_TRIPWIRES_ENV_VAR, cap)
  previews = [
    _preview("residential", "Main St", 10, 0, 20, 10),
    _preview("footway", "West Walk", 0, 0, 10, 10),
    _preview("footway", "East Walk", 20, 0, 30, 10),
  ]

  if expected is osm_tripwire.TripwireLimitError:
    with pytest.raises(expected):
      osm_tripwire.build_boundary_tripwires(previews, ["road", "pedestrian"], bounds)
  else:
    tripwires = osm_tripwire.build_boundary_tripwires(previews, ["road", "pedestrian"], bounds)
    assert sorted(t["name"] for t in tripwires) == expected


# --- contact geometry -----------------------------------------------------------------------


def test_shared_edge_between_two_squares():
  # The adjacency buffer used to leave 1 m perpendicular stubs at both ends of the shared edge.
  road = _square(0, 0, 10, 10)
  pedestrian = _square(10, 0, 20, 10)

  (tripwire,) = osm_tripwire._pair_tripwires(
    [(road, "Main St")], [(pedestrian, "Sidewalk")], "road", "pedestrian")

  assert tripwire["type"] == tripwire["group"] == "Road -> Pedestrian"
  assert tripwire["name"] == "Main St / Sidewalk"
  assert len(tripwire["points"]) == 2
  (x0, y0), (x1, y1) = tripwire["points"]
  assert x0 == pytest.approx(10) and x1 == pytest.approx(10)
  assert abs(y1 - y0) >= 10 - 1e-6
  # Right-hand normal of direction (dx, dy) is (dy, -dx). The pedestrian side is +x,
  # so the segment must run toward +y for its right side to face the pedestrian.
  assert y1 - y0 > 0
  assert _signed_side(tripwire, 15, 5)


def _road_and(second_box):
  return [_preview("residential", "A", 0, 0, 10, 10), _preview("footway", "B", *second_box)]


TOL = osm_tripwire.TRIPWIRE_ADJACENCY_TOL_M
EXACT = 1e-6


@pytest.mark.parametrize(
  ("previews", "expected_count", "x_tol"),
  [
    pytest.param(_road_and((10, 0, 20, 10)), 1, EXACT, id="full shared edge"),
    pytest.param(_road_and((10, 0, 20, 5)), 1, EXACT, id="partial edge, lower half"),
    pytest.param(_road_and((10, 3, 20, 8)), 1, EXACT, id="partial edge, middle"),
    pytest.param(_road_and((10, -5, 20, 15)), 1, EXACT, id="edge shorter than the second box"),
    pytest.param(_road_and((10 + TOL - 0.1, 0, 20 + TOL - 0.1, 10)), 1, TOL, id="gap just inside the tolerance"),
    pytest.param(_road_and((10 + TOL + 0.1, 0, 20 + TOL + 0.1, 10)), 0, TOL, id="gap just outside the tolerance"),
    pytest.param(_road_and((10, 10, 20, 20)), 0, EXACT, id="touching only at a corner"),
    pytest.param(_road_and((50, 50, 60, 60)), 0, EXACT, id="disjoint categories"),
    pytest.param([], 0, EXACT, id="no previews"),
    pytest.param(_road_and((10, 0, 20, 10))[:1], 0, EXACT, id="missing pedestrian category"),
    pytest.param(_road_and((10, 0, 20, 10))[1:], 0, EXACT, id="missing road category"),
    pytest.param([_preview("bridleway", "Trail", 0, 0, 10, 10), _preview("rail", "x", 10, 0, 20, 10)], 0, EXACT,
                 id="unrelated way types"),
  ],
)
def test_contact_edge_count(previews, expected_count, x_tol):
  tripwires = osm_tripwire.build_boundary_tripwires(previews, ["road", "pedestrian"])

  assert len(tripwires) == expected_count
  assert all(abs(x - 10) < x_tol for t in tripwires for x, _ in t["points"])


@pytest.mark.parametrize(
  ("previews", "expected_count", "min_x"),
  [
    # Two stacked roads touch one sidewalk; the upper road's top outline meets the contact only
    # at a corner and must not be emitted.
    pytest.param([
      _preview("residential", "Main St", 0, 0, 10, 10),
      _preview("residential", "Main St", 0, 10, 10, 20),
      _preview("footway", "Sidewalk", 10, 0, 20, 20),
    ], 1, 9, id="stays on the contact edge, not outer outlines"),
    # An L-shaped sidewalk wraps the road corner, so the contact bends once.
    pytest.param([
      _preview("residential", "Main St", 0, 0, 10, 10),
      {"type": "footway", "name": "Sidewalk",
       "points": [(10, 0), (20, 0), (20, 20), (0, 20), (0, 10), (10, 10)]},
    ], 2, 0, id="one tripwire per straight segment of a polyline boundary"),
  ],
)
def test_contact_geometry(previews, expected_count, min_x):
  tripwires = osm_tripwire.build_boundary_tripwires(previews, ["road", "pedestrian"])

  assert len(tripwires) == expected_count
  assert all(len(t["points"]) == 2 for t in tripwires)
  assert all(x >= min_x - 1e-6 for t in tripwires for x, _ in t["points"])


def test_empty_degenerate_and_invalid_polygons_are_skipped():
  previews = [
    _preview("footway", "Sidewalk", 10, 0, 20, 10),
    {"type": "residential", "name": "Flat", "points": [(0, 0), (5, 0), (10, 0)]},   # zero area
    {"type": "residential", "name": "Dot", "points": [(1, 1), (1, 1), (1, 1)]},     # one point
    {"type": "residential", "name": "Bowtie", "points": [(0, 0), (10, 10), (10, 0), (0, 10)]},
    {"type": "path", "name": "Other", "points": [(40, 40), (41, 40), (41, 41)]},     # unrelated
  ]

  tripwires = osm_tripwire.build_boundary_tripwires(previews, ["road", "pedestrian"])

  # Only the self-intersecting bowtie, repaired by buffer(0), can touch the sidewalk.
  assert all(t["name"].startswith("Bowtie / ") for t in tripwires)


# --- orientation ----------------------------------------------------------------------------


def _signed_side(tripwire, x, y):
  """True if (x, y) is on the right-hand side of a two-point tripwire."""
  (x0, y0), (x1, y1) = tripwire["points"]
  return (x1 - x0) * (y - y0) - (y1 - y0) * (x - x0) < 0


def test_reversed_category_order_flips_group_and_direction():
  previews = [
    _preview("residential", "Main St", 0, 0, 10, 10),
    _preview("footway", "Sidewalk", 10, 0, 20, 10),
  ]

  (forward,) = osm_tripwire.build_pair_tripwires(previews, [("road", "pedestrian")])
  (backward,) = osm_tripwire.build_pair_tripwires(previews, [("pedestrian", "road")])
  (raw,) = osm_tripwire.build_pair_tripwires(previews, [("residential", "footway")])

  assert forward["group"] == "Road -> Pedestrian"
  assert backward["group"] == "Pedestrian -> Road"
  assert raw["group"] == "Residential Street -> Walking Path"
  assert forward["name"] == "Main St / Sidewalk"
  assert backward["name"] == "Sidewalk / Main St"
  assert forward["points"] == backward["points"][::-1]


def _crossing_previews(reverse_rings=False, swap_list_order=False):
  previews = [
    _preview("residential", "Main St", 9, 0, 11, 10, reverse=reverse_rings),   # vertical road
    _preview("footway", "Crossing", 0, 4, 20, 6, reverse=reverse_rings),       # horizontal strip
  ]
  return previews[::-1] if swap_list_order else previews


def test_overlapping_categories_orient_toward_the_part_unique_to_the_second():
  # The footway strip crosses the road strip. On the road's edge inside the footway, both
  # probes sit inside the footway; the right side must still be the footway-only side.
  tripwires = osm_tripwire.build_pair_tripwires(_crossing_previews(), [("road", "pedestrian")])

  by_x = {round(t["points"][0][0]): t for t in tripwires}
  assert set(by_x) == {9, 11}
  assert _signed_side(by_x[9], 8.5, 5)    # footway-only side is x < 9
  assert not _signed_side(by_x[9], 9.5, 5)
  assert _signed_side(by_x[11], 11.5, 5)  # footway-only side is x > 11
  assert not _signed_side(by_x[11], 10.5, 5)


@pytest.mark.parametrize("reverse_rings", [False, True])
@pytest.mark.parametrize("swap_list_order", [False, True])
def test_overlap_orientation_is_independent_of_input_order_and_ring_direction(
    reverse_rings, swap_list_order):
  reference = osm_tripwire.build_pair_tripwires(_crossing_previews(), [("road", "pedestrian")])

  result = osm_tripwire.build_pair_tripwires(
    _crossing_previews(reverse_rings, swap_list_order), [("road", "pedestrian")])

  assert _shape(result) == _shape(reference)


@pytest.mark.parametrize(
  ("coords", "second_only", "first_only", "expected"),
  [
    pytest.param([(5, 5), (0, 0)], None, None, [(0, 0), (5, 5)], id="no polygons, reversed input"),
    pytest.param([(0, 0), (5, 5)], None, None, [(0, 0), (5, 5)], id="no polygons, forward input"),
    # Second category lies entirely inside the first: the right side must face away from first_only.
    pytest.param([(12, 0), (12, 5)], Polygon(), _square(0, 0, 10, 10), [(12, 0), (12, 5)],
                 id="first_only alone, right side already faces away"),
    pytest.param([(12, 5), (12, 0)], Polygon(), _square(0, 0, 10, 10), [(12, 0), (12, 5)],
                 id="first_only alone, flipped input"),
    pytest.param([(0, 0), (10, 0)], _square(0, 1, 10, 2), None, [(10, 0), (0, 0)],
                 id="second_only on the left flips the line"),
    pytest.param([(3, 4), (3, 4)], _square(0, 0, 1, 1), None, [(3, 4), (3, 4)],
                 id="zero-length line: both probes coincide"),
  ],
)
def test_orient_toward(coords, second_only, first_only, expected):
  oriented = osm_tripwire._orient_toward(LineString(coords), second_only, first_only)

  assert list(oriented.coords) == expected


# --- names ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
  ("names", "reserved", "expected"),
  [
    pytest.param(["A / B"] * 4 + ["C / D"], (), ["A / B", "A / B-2", "A / B-3", "A / B-4", "C / D"],
                 id="repeats are numbered and others untouched"),
    pytest.param(["A / B", "A / B", "A / B-2"], (), ["A / B", "A / B-3", "A / B-2"],
                 id="suffix skips a name used later in the batch"),
    pytest.param(["A / B"], ("A / B", "A / B-2"), ["A / B-3"],
                 id="suffix skips reserved scene names"),
  ],
)
def test_assign_unique_names_across_batch_and_reserved(names, reserved, expected):
  tripwires = [{"name": name} for name in names]

  osm_tripwire._assign_unique_names(tripwires, reserved)

  assert [t["name"] for t in tripwires] == expected


@pytest.mark.parametrize(
  ("road_name", "walk_name", "copies", "base"),
  [
    pytest.param("Main St", "Sidewalk", 2, "Main St / Sidewalk", id="repeated names are numbered"),
    pytest.param("R" * 150, "F" * 150, 1, "R" * 150 + " / " + "F" * (LIMIT - 153),
                 id="long names are truncated to the limit"),
    pytest.param("R" * 150, "F" * 150, 12, "R" * 150 + " / " + "F" * (LIMIT - 153),
                 id="repeated long names stay within the limit when numbered"),
  ],
)
def test_tripwire_names_are_numbered_and_fit_the_limit(road_name, walk_name, copies, base):
  previews = []
  for index in range(copies):
    y = 50 * index
    previews += [_preview("residential", road_name, 0, y, 10, y + 10),
                 _preview("footway", walk_name, 10, y, 20, y + 10)]

  names = [t["name"] for t in osm_tripwire.build_boundary_tripwires(previews, ["road", "pedestrian"])]

  assert len(names) == len(set(names)) == copies
  assert all(len(name) <= LIMIT for name in names)
  assert base in names
  if copies > 1:
    assert f"{base[:LIMIT - 2]}-2" in names


# --- selection bounds -----------------------------------------------------------------------


@pytest.mark.parametrize(
  ("points", "expected"),
  [
    ([(2, 2), (8, 8)], True),        # fully inside
    ([(-5, 5), (15, 5)], True),      # crosses the box without an endpoint inside
    ([(5, 5), (20, 5)], True),       # partially inside
    ([(10, 5), (20, 5)], True),      # touches the boundary exactly
    ([(20, 20), (30, 30)], False),   # fully outside
    ([(11, 0), (11, 10)], False),    # runs alongside, just outside
  ],
)
def test_tripwire_overlaps_bounds(points, expected):
  assert osm_tripwire.tripwire_overlaps_bounds(points, BOUNDS) is expected


def test_filter_tripwires_by_bounds_keeps_full_unclipped_points():
  tripwires = [
    {"name": "inside", "points": [(2, 2), (8, 8)]},
    {"name": "partial", "points": [(5, 5), (20, 5)]},
    {"name": "outside", "points": [(20, 20), (30, 30)]},
  ]

  result = osm_tripwire.filter_tripwires_by_bounds(tripwires, BOUNDS)

  assert [t["name"] for t in result] == ["inside", "partial"]
  assert result[1]["points"] == [(5, 5), (20, 5)]
