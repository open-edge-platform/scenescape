# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Pure-function unit tests for OSM ROI bounds filtering and width/geometry
derivation (no DB needed)."""

import numpy as np
import pytest
from shapely.geometry import Polygon

from manager import osm_roi
from scene_common.earth_lla import convertLLAToECEF

BOUNDS = {"minX": 0, "minY": 0, "maxX": 10, "maxY": 10}


@pytest.mark.parametrize(
  ("points", "expected"),
  [
    ([(1, 1), (2, 1), (2, 2)], True),        # fully inside
    ([(-5, -5), (5, 5), (5, -5)], True),     # straddles a corner
    ([(20, 20), (21, 20), (21, 21)], False), # fully outside, no overlap
    ([(10, 10), (11, 10), (11, 11)], True),  # touches the boundary exactly
  ],
)
def test_roi_overlaps_bounds(points, expected):
  assert osm_roi.roi_overlaps_bounds(points, BOUNDS) is expected


def test_filter_by_bounds_keeps_full_unclipped_points():
  previews = [
    {"name": "inside", "points": [(1, 1), (2, 1), (2, 2)]},
    {"name": "straddling", "points": [(-5, -5), (5, 5), (5, -5)]},
    {"name": "outside", "points": [(20, 20), (21, 20), (21, 21)]},
  ]

  result = osm_roi.filter_by_bounds(previews, BOUNDS)

  assert [p["name"] for p in result] == ["inside", "straddling"]
  # Points must be returned unmodified - no clipping to the box.
  straddling = next(p for p in result if p["name"] == "straddling")
  assert straddling["points"] == [(-5, -5), (5, 5), (5, -5)]


@pytest.mark.parametrize(
  ("tags", "way_type", "expected"),
  [
    ({"width": "0"}, "secondary", 8.0),    # zero width falls back to type default
    ({"width": "-5"}, "secondary", 8.0),   # negative width falls back to type default
    ({"width": "nan"}, "secondary", 8.0),  # non-finite width falls back to type default
    ({"width": "inf"}, "secondary", 8.0),  # non-finite width falls back to type default
    ({"lanes": "0"}, "secondary", 8.0),    # zero lanes falls back to type default
    ({"lanes": "-2"}, "secondary", 8.0),   # negative lanes falls back to type default
    ({"lanes": "1" * 400}, "secondary", 8.0),   # lanes * lane width overflows float; falls back
    ({"lanes": "1" * 5000}, "secondary", 8.0),  # beyond int parsing limit; falls back
    ({"width": "7.5"}, "secondary", 7.5),  # positive explicit width is honored
    ({"lanes": "2"}, "secondary", 7.0),    # positive lane count is honored (2 * 3.5)
    ({"lanes": "0"}, "footway", 3.0),      # lanes ignored for non-lane-based types
  ],
)
def test_get_width_m_rejects_nonpositive_or_nonfinite_widths(tags, way_type, expected):
  assert osm_roi.get_width_m(tags, way_type) == expected


def test_line_to_polygons_skips_degenerate_zero_width_buffer():
  # A zero-width buffer produces an empty polygon; it must be dropped instead
  # of appended as a preview with points == [] (which would later blow up
  # roi_overlaps_bounds's Polygon(points) construction).
  polygons = osm_roi.line_to_polygons([(0, 0), (10, 0)], width_m=0)

  assert polygons == []


def test_line_to_polygons_then_roi_overlaps_bounds_does_not_raise():
  # End-to-end regression for the "lanes=0 / width=0" crash: previews built
  # from a zero width must never reach roi_overlaps_bounds with degenerate
  # points, since filter_by_bounds is run on whatever line_to_polygons yields.
  width_m = osm_roi.get_width_m({"lanes": "0"}, "secondary")
  polygons = osm_roi.line_to_polygons([(0, 0), (10, 0)], width_m)

  assert all(len(points) >= 3 for points in polygons)
  for points in polygons:
    osm_roi.roi_overlaps_bounds(points, BOUNDS)


def test_bbox_from_map_corners_rejects_antimeridian_crossing():
  corners = [[10.0, 179.9999, 0], [10.001, 179.9999, 0], [10.001, -179.9999, 0], [10.0, -179.9999, 0]]

  with pytest.raises(osm_roi.OsmRoiError, match="antimeridian"):
    osm_roi.bbox_from_map_corners(corners)


def test_bbox_from_map_corners_regular_scene():
  corners = [[10.0, 20.0, 0], [10.001, 20.0, 0], [10.001, 20.001, 0], [10.0, 20.001, 0]]

  assert osm_roi.bbox_from_map_corners(corners) == (10.0, 20.0, 10.001, 20.001)


def test_lla_to_local_xy_inverts_trs_matrix():
  trs = np.eye(4)
  trs[:3, 3] = convertLLAToECEF([10.0, 20.0, 0.0])
  expected = convertLLAToECEF([10.0001, 20.0001, 0.0]) - trs[:3, 3]

  x, y = osm_roi.lla_to_local_xy(trs.tolist(), 10.0001, 20.0001)

  assert (x, y) == pytest.approx((expected[0], expected[1]))


def test_lla_to_local_xy_requires_trs_matrix():
  with pytest.raises(osm_roi.OsmRoiError):
    osm_roi.lla_to_local_xy(None, 10.0, 20.0)


def _square(x0, y0, x1, y1):
  return Polygon([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])


def test_pair_tripwires_type_matches_group_label():
  road = _square(0, 0, 10, 10)
  pedestrian = _square(10, 0, 20, 10)

  tripwires = osm_roi._pair_tripwires([(road, "Main St")], [(pedestrian, "Sidewalk")], "road", "pedestrian")

  assert tripwires, "a shared edge should produce at least one tripwire"
  for tripwire in tripwires:
    assert tripwire["group"] == "Road -> Pedestrian"
    assert tripwire["type"] == tripwire["group"]
    assert len(tripwire["points"]) == 2


def test_pair_tripwires_named_after_adjacent_rois():
  road = _square(0, 0, 10, 10)
  pedestrian = _square(10, 0, 20, 10)

  tripwires = osm_roi._pair_tripwires([(road, "Main St")], [(pedestrian, "Sidewalk")], "road", "pedestrian")

  assert tripwires
  for tripwire in tripwires:
    assert tripwire["name"] == "Main St / Sidewalk"


def test_pair_tripwires_stay_on_contact_edge_not_outer_outlines():
  # Two stacked road polygons touch one sidewalk; the top outline of the upper
  # road polygon meets the contact only at a corner and must not be emitted.
  lower_road = _square(0, 0, 10, 10)
  upper_road = _square(0, 10, 10, 20)
  sidewalk = _square(10, 0, 20, 20)

  tripwires = osm_roi._pair_tripwires(
    [(lower_road, "Main St"), (upper_road, "Main St")],
    [(sidewalk, "Sidewalk")],
    "road",
    "pedestrian",
  )

  assert tripwires
  for tripwire in tripwires:
    assert all(x >= 9 - 1e-6 for x, _ in tripwire["points"])


def test_build_boundary_tripwires_numbers_repeated_names():
  previews = [
    {"type": "residential", "name": "Main St", "points": [(0, 0), (10, 0), (10, 10), (0, 10)]},
    {"type": "footway", "name": "Sidewalk", "points": [(10, 0), (20, 0), (20, 10), (10, 10)]},
    {"type": "residential", "name": "Main St", "points": [(0, 50), (10, 50), (10, 60), (0, 60)]},
    {"type": "footway", "name": "Sidewalk", "points": [(10, 50), (20, 50), (20, 60), (10, 60)]},
  ]

  tripwires = osm_roi.build_boundary_tripwires(previews, ["road", "pedestrian"])

  names = [t["name"] for t in tripwires]
  assert "Main St / Sidewalk" in names
  assert "Main St / Sidewalk-2" in names
  assert len(names) == len(set(names))


def test_pair_tripwires_orients_second_category_on_right():
  road = _square(0, 0, 10, 10)
  pedestrian = _square(10, 0, 20, 10)

  tripwires = osm_roi._pair_tripwires([(road, "Main St")], [(pedestrian, "Sidewalk")], "road", "pedestrian")

  # The 1 m adjacency buffer can also pick up short corner slivers; only the
  # vertical shared edge at x=10 is checked here.
  shared_edge = [
    t for t in tripwires
    if all(abs(x - 10.0) < 1e-6 for x, _ in t["points"])
  ]
  assert shared_edge, "the vertical shared edge should produce a tripwire"
  # Right-hand normal of direction (dx, dy) is (dy, -dx). The pedestrian side is +x,
  # so the segment must run toward +y for its right side to face the pedestrian.
  for tripwire in shared_edge:
    (_, y0), (_, y1) = tripwire["points"]
    assert y1 - y0 > 0


def test_pair_tripwires_disjoint_categories_yield_no_tripwires():
  road = _square(0, 0, 10, 10)
  bike = _square(50, 50, 60, 60)

  assert osm_roi._pair_tripwires([(road, "Main St")], [(bike, "Bike Path")], "road", "bike") == []


def test_pair_tripwires_missing_category_yields_no_tripwires():
  road = _square(0, 0, 10, 10)

  assert osm_roi._pair_tripwires([(road, "Main St")], [], "road", "pedestrian") == []
  assert osm_roi._pair_tripwires([], [(road, "Main St")], "pedestrian", "road") == []
