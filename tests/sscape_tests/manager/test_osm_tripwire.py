# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Pure-function unit tests for OSM tripwire derivation (no DB needed)."""

import logging

import pytest
from shapely.geometry import LineString, Polygon

from manager import osm_tripwire

BOUNDS = {"minX": 0, "minY": 0, "maxX": 10, "maxY": 10}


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
    (["road", "bridleway"], ["road", "bridleway"]),         # raw type outside every preset
    (["pedestrian", "primary_link"], ["pedestrian", "primary_link"]),  # raw type from the road preset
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


def test_normalize_tripwire_categories_accepts_longest_allowed_list():
  entries = ["road", "pedestrian", "bike", "bridleway", "busway", "corridor", "raceway",
             "services", "via_ferrata", "escape", "elevator", "construction"]
  assert len(entries) == osm_tripwire.MAX_TRIPWIRE_CATEGORIES

  assert osm_tripwire.normalize_tripwire_categories(entries) == entries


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


def test_three_categories_give_three_pairs_in_request_order():
  pairs = osm_tripwire.pairs_from_categories(["road", "pedestrian", "bike"])

  assert pairs == [("road", "pedestrian"), ("road", "bike"), ("pedestrian", "bike")]


def test_category_labels_for_presets_and_raw_types():
  assert osm_tripwire.category_label("road") == "Road"
  assert osm_tripwire.category_label("footway") == "Walking Path"
  assert osm_tripwire.category_label("bus_guideway") == "Bus Guideway"


def test_presets_are_data_driven_and_cover_the_labels():
  assert set(osm_tripwire.TRIPWIRE_CATEGORY_LABELS) == set(osm_tripwire.TRIPWIRE_CATEGORIES)
  assert osm_tripwire.way_category("cycleway") == "bike"
  assert osm_tripwire.way_category("bridleway") is None


def test_describe_categories_lists_presets_way_types_and_limits(monkeypatch):
  monkeypatch.setenv(osm_tripwire.MAX_TRIPWIRES_ENV_VAR, "7")

  described = osm_tripwire.describe_categories()

  keys = [c["key"] for c in described["categories"]]
  assert keys == list(osm_tripwire.TRIPWIRE_CATEGORIES)
  assert "footway" in described["way_types"]
  assert described["limits"] == {
    "max_types": osm_tripwire.MAX_TRIPWIRE_CATEGORIES,
    "max_pairs": osm_tripwire.MAX_TRIPWIRE_PAIRS,
    "max_tripwires": 7,
  }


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
def test_get_max_tripwires(monkeypatch, raw, expected):
  if raw is None:
    monkeypatch.delenv(osm_tripwire.MAX_TRIPWIRES_ENV_VAR, raising=False)
  else:
    monkeypatch.setenv(osm_tripwire.MAX_TRIPWIRES_ENV_VAR, raw)

  assert osm_tripwire.get_max_tripwires() == expected


def test_get_max_tripwires_warns_on_invalid_value(monkeypatch, caplog):
  monkeypatch.setenv(osm_tripwire.MAX_TRIPWIRES_ENV_VAR, "abc")

  with caplog.at_level(logging.WARNING):
    osm_tripwire.get_max_tripwires()

  assert osm_tripwire.MAX_TRIPWIRES_ENV_VAR in caplog.text


def _two_footways_beside_a_road():
  return [
    _preview("residential", "Main St", 10, 0, 20, 10),
    _preview("footway", "West Walk", 0, 0, 10, 10),
    _preview("footway", "East Walk", 20, 0, 30, 10),
  ]


def test_build_boundary_tripwires_raises_when_cap_exceeded(monkeypatch):
  monkeypatch.setenv(osm_tripwire.MAX_TRIPWIRES_ENV_VAR, "1")

  with pytest.raises(osm_tripwire.TripwireLimitError):
    osm_tripwire.build_boundary_tripwires(_two_footways_beside_a_road(), ["road", "pedestrian"])


def test_build_boundary_tripwires_allows_exactly_the_cap(monkeypatch):
  monkeypatch.setenv(osm_tripwire.MAX_TRIPWIRES_ENV_VAR, "2")

  tripwires = osm_tripwire.build_boundary_tripwires(
    _two_footways_beside_a_road(), ["road", "pedestrian"])

  assert len(tripwires) == 2


def test_cap_counts_only_tripwires_kept_by_bounds(monkeypatch):
  monkeypatch.setenv(osm_tripwire.MAX_TRIPWIRES_ENV_VAR, "1")
  west_only = {"minX": 0, "minY": 0, "maxX": 11, "maxY": 10}

  tripwires = osm_tripwire.build_boundary_tripwires(
    _two_footways_beside_a_road(), ["road", "pedestrian"], west_only)

  assert [t["name"] for t in tripwires] == ["Main St / West Walk"]


# --- contact geometry -----------------------------------------------------------------------


def test_pair_tripwires_type_matches_group_label():
  road = _square(0, 0, 10, 10)
  pedestrian = _square(10, 0, 20, 10)

  tripwires = osm_tripwire._pair_tripwires(
    [(road, "Main St")], [(pedestrian, "Sidewalk")], "road", "pedestrian")

  assert tripwires, "a shared edge should produce at least one tripwire"
  for tripwire in tripwires:
    assert tripwire["group"] == "Road -> Pedestrian"
    assert tripwire["type"] == tripwire["group"]
    assert len(tripwire["points"]) == 2


def test_pair_tripwires_named_after_adjacent_rois():
  road = _square(0, 0, 10, 10)
  pedestrian = _square(10, 0, 20, 10)

  tripwires = osm_tripwire._pair_tripwires(
    [(road, "Main St")], [(pedestrian, "Sidewalk")], "road", "pedestrian")

  assert [t["name"] for t in tripwires] == ["Main St / Sidewalk"]


def test_shared_edge_between_two_squares_yields_exactly_one_tripwire():
  # The adjacency buffer used to leave 1 m perpendicular stubs at both ends of the shared edge.
  road = _square(0, 0, 10, 10)
  pedestrian = _square(10, 0, 20, 10)

  tripwires = osm_tripwire._pair_tripwires(
    [(road, "Main St")], [(pedestrian, "Sidewalk")], "road", "pedestrian")

  assert len(tripwires) == 1
  (x0, y0), (x1, y1) = tripwires[0]["points"]
  assert x0 == pytest.approx(10) and x1 == pytest.approx(10)
  assert abs(y1 - y0) >= 10 - 1e-6


@pytest.mark.parametrize("second_box", [(10, 0, 20, 5), (10, 3, 20, 8), (10, -5, 20, 15)])
def test_partial_shared_edge_yields_one_tripwire_without_stubs(second_box):
  tripwires = osm_tripwire._pair_tripwires(
    [(_square(0, 0, 10, 10), "A")], [(_square(*second_box), "B")], "road", "pedestrian")

  assert len(tripwires) == 1
  assert all(abs(x - 10) < 1e-6 for x, _ in tripwires[0]["points"])


def test_polygons_touching_only_at_a_corner_yield_no_tripwires():
  tripwires = osm_tripwire._pair_tripwires(
    [(_square(0, 0, 10, 10), "A")], [(_square(10, 10, 20, 20), "B")], "road", "pedestrian")

  assert tripwires == []


def test_pair_tripwires_stay_on_contact_edge_not_outer_outlines():
  # Two stacked road polygons touch one sidewalk; the top outline of the upper
  # road polygon meets the contact only at a corner and must not be emitted.
  lower_road = _square(0, 0, 10, 10)
  upper_road = _square(0, 10, 10, 20)
  sidewalk = _square(10, 0, 20, 20)

  tripwires = osm_tripwire._pair_tripwires(
    [(lower_road, "Main St"), (upper_road, "Main St")],
    [(sidewalk, "Sidewalk")],
    "road",
    "pedestrian",
  )

  assert len(tripwires) == 1
  assert all(x >= 9 - 1e-6 for x, _ in tripwires[0]["points"])


def test_polyline_boundary_yields_one_tripwire_per_straight_segment():
  # An L-shaped sidewalk wraps the road corner, so the contact bends once.
  road = _square(0, 0, 10, 10)
  sidewalk = Polygon([(10, 0), (20, 0), (20, 20), (0, 20), (0, 10), (10, 10)])

  tripwires = osm_tripwire._pair_tripwires(
    [(road, "Main St")], [(sidewalk, "Sidewalk")], "road", "pedestrian")

  assert len(tripwires) == 2
  assert all(len(t["points"]) == 2 for t in tripwires)


@pytest.mark.parametrize(
  ("gap", "expected_count"),
  [
    (osm_tripwire.TRIPWIRE_ADJACENCY_TOL_M - 0.1, 1),  # just inside the tolerance
    (osm_tripwire.TRIPWIRE_ADJACENCY_TOL_M + 0.1, 0),  # just outside the tolerance
    (0.0, 1),
  ],
)
def test_adjacency_tolerance_gap(gap, expected_count):
  tripwires = osm_tripwire._pair_tripwires(
    [(_square(0, 0, 10, 10), "A")], [(_square(10 + gap, 0, 20 + gap, 10), "B")],
    "road", "pedestrian")

  assert len(tripwires) == expected_count


def test_minimum_tripwire_length_exceeds_adjacency_tolerance():
  # Ends of a shared edge leave fragments up to the tolerance long; they must fall below the minimum.
  assert osm_tripwire.MIN_TRIPWIRE_LENGTH_M > osm_tripwire.TRIPWIRE_ADJACENCY_TOL_M


def test_pair_tripwires_disjoint_categories_yield_no_tripwires():
  road = _square(0, 0, 10, 10)
  bike = _square(50, 50, 60, 60)

  assert osm_tripwire._pair_tripwires([(road, "Main St")], [(bike, "Bike Path")], "road", "bike") == []


def test_pair_tripwires_missing_category_yields_no_tripwires():
  road = _square(0, 0, 10, 10)

  assert osm_tripwire._pair_tripwires([(road, "Main St")], [], "road", "pedestrian") == []
  assert osm_tripwire._pair_tripwires([], [(road, "Main St")], "pedestrian", "road") == []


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


def test_empty_previews_yield_no_tripwires():
  assert osm_tripwire.build_boundary_tripwires([], ["road", "pedestrian"]) == []


def test_previews_of_unrelated_way_types_yield_no_tripwires():
  previews = [_preview("bridleway", "Trail", 0, 0, 10, 10), _preview("rail", "x", 10, 0, 20, 10)]

  assert osm_tripwire.build_boundary_tripwires(previews, ["road", "pedestrian"]) == []


# --- orientation ----------------------------------------------------------------------------


def _signed_side(tripwire, x, y):
  """True if (x, y) is on the right-hand side of a two-point tripwire."""
  (x0, y0), (x1, y1) = tripwire["points"]
  return (x1 - x0) * (y - y0) - (y1 - y0) * (x - x0) < 0


def test_pair_tripwires_orients_second_category_on_right():
  road = _square(0, 0, 10, 10)
  pedestrian = _square(10, 0, 20, 10)

  (tripwire,) = osm_tripwire._pair_tripwires(
    [(road, "Main St")], [(pedestrian, "Sidewalk")], "road", "pedestrian")

  # Right-hand normal of direction (dx, dy) is (dy, -dx). The pedestrian side is +x,
  # so the segment must run toward +y for its right side to face the pedestrian.
  (_, y0), (_, y1) = tripwire["points"]
  assert y1 - y0 > 0
  assert _signed_side(tripwire, 15, 5)


def test_reversed_category_order_flips_group_and_direction():
  previews = [
    _preview("residential", "Main St", 0, 0, 10, 10),
    _preview("footway", "Sidewalk", 10, 0, 20, 10),
  ]

  (forward,) = osm_tripwire.build_pair_tripwires(previews, [("road", "pedestrian")])
  (backward,) = osm_tripwire.build_pair_tripwires(previews, [("pedestrian", "road")])

  assert forward["group"] == "Road -> Pedestrian"
  assert backward["group"] == "Pedestrian -> Road"
  assert forward["name"] == "Main St / Sidewalk"
  assert backward["name"] == "Sidewalk / Main St"
  assert forward["points"] == backward["points"][::-1]


def test_raw_way_type_pairs_use_their_own_labels():
  previews = [
    _preview("residential", "Main St", 0, 0, 10, 10),
    _preview("footway", "Sidewalk", 10, 0, 20, 10),
  ]

  (tripwire,) = osm_tripwire.build_pair_tripwires(previews, [("residential", "footway")])

  assert tripwire["group"] == "Residential Street -> Walking Path"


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


def test_orient_toward_breaks_remaining_ties_with_a_fixed_rule():
  line = LineString([(5, 5), (0, 0)])
  reversed_line = LineString([(0, 0), (5, 5)])

  assert list(osm_tripwire._orient_toward(line, None, None).coords) == [(0, 0), (5, 5)]
  assert list(osm_tripwire._orient_toward(reversed_line, None, None).coords) == [(0, 0), (5, 5)]


def test_orient_toward_uses_first_only_when_second_only_is_empty():
  # Second category lies entirely inside the first: the right side must face away from first_only.
  first_only = _square(0, 0, 10, 10)
  line = LineString([(12, 0), (12, 5)])  # right-hand side is +x, away from first_only

  oriented = osm_tripwire._orient_toward(line, Polygon(), first_only)

  assert list(oriented.coords) == [(12.0, 0.0), (12.0, 5.0)]
  flipped = osm_tripwire._orient_toward(LineString([(12, 5), (12, 0)]), Polygon(), first_only)
  assert list(flipped.coords) == [(12.0, 0.0), (12.0, 5.0)]


def test_side_probes_of_zero_length_line_collapse_to_one_point():
  left, right = osm_tripwire._side_probes(LineString([(3, 4), (3, 4)]))

  assert (left.x, left.y) == (right.x, right.y) == (3, 4)


def test_side_probes_are_on_either_side_of_a_line():
  left, right = osm_tripwire._side_probes(LineString([(0, 0), (10, 0)]))

  # Moving along +x, the right-hand side is -y.
  assert right.y == pytest.approx(-osm_tripwire.TRIPWIRE_ORIENT_PROBE_M)
  assert left.y == pytest.approx(osm_tripwire.TRIPWIRE_ORIENT_PROBE_M)


# --- names ----------------------------------------------------------------------------------


def test_build_boundary_tripwires_numbers_repeated_names():
  previews = [
    {"type": "residential", "name": "Main St", "points": [(0, 0), (10, 0), (10, 10), (0, 10)]},
    {"type": "footway", "name": "Sidewalk", "points": [(10, 0), (20, 0), (20, 10), (10, 10)]},
    {"type": "residential", "name": "Main St", "points": [(0, 50), (10, 50), (10, 60), (0, 60)]},
    {"type": "footway", "name": "Sidewalk", "points": [(10, 50), (20, 50), (20, 60), (10, 60)]},
  ]

  tripwires = osm_tripwire.build_boundary_tripwires(previews, ["road", "pedestrian"])

  names = [t["name"] for t in tripwires]
  assert "Main St / Sidewalk" in names
  assert "Main St / Sidewalk-2" in names
  assert len(names) == len(set(names))


def test_number_repeated_names_with_three_or_more():
  tripwires = [{"name": "A / B"} for _ in range(4)] + [{"name": "C / D"}]

  osm_tripwire._number_repeated_names(tripwires)

  assert [t["name"] for t in tripwires] == ["A / B", "A / B-2", "A / B-3", "A / B-4", "C / D"]


def test_long_osm_names_are_truncated_to_the_tripwire_name_limit():
  limit = osm_tripwire.TRIPWIRE_NAME_MAX_LENGTH
  previews = [
    _preview("residential", "R" * 150, 0, 0, 10, 10),
    _preview("footway", "F" * 150, 10, 0, 20, 10),
  ]

  (tripwire,) = osm_tripwire.build_boundary_tripwires(previews, ["road", "pedestrian"])

  assert len(tripwire["name"]) == limit
  assert tripwire["name"].startswith("R" * 150 + " / F")


def test_repeated_long_names_stay_within_the_limit_when_numbered():
  limit = osm_tripwire.TRIPWIRE_NAME_MAX_LENGTH
  tripwires = [{"name": "x" * limit} for _ in range(12)]

  osm_tripwire._number_repeated_names(tripwires)

  assert all(len(t["name"]) <= limit for t in tripwires)
  assert len({t["name"] for t in tripwires}) == 12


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
