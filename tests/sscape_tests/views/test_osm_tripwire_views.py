#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests for the OSM tripwire preview, accept and category-discovery endpoints."""

import json
import uuid
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from manager import osm_tripwire
from manager.models import Scene, Tripwire, TripwirePoint
from manager.osm_query import FeatureLimitError, OsmQueryError
from manager.osm_roi import OsmRoiError
from scene_common.earth_lla import calculateTRSLocal2LLAFromSurfacePoints

MAP_CORNERS_LLA = [
  [37.38685435, -121.96408120, 8.0],
  [37.38693520, -121.96408120, 8.0],
  [37.38693520, -121.96413896, 8.0],
  [37.38685435, -121.96413896, 8.0],
]
MAP_XYZ_CORNERS = [[0, 0, 0], [100, 0, 0], [100, 100, 0], [0, 100, 0]]

BUILD_PREVIEWS = "manager.osm_roi.build_roi_previews"


def _ring(x0, y0, x1, y1):
  return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def _roi_previews():
  """A road with a sidewalk on its east side and a bike path beyond the sidewalk."""
  return [
    {"type": "residential", "name": "Main St", "points": _ring(0, 0, 10, 10)},
    {"type": "footway", "name": "Sidewalk", "points": _ring(10, 0, 20, 10)},
    {"type": "cycleway", "name": "Bike Lane", "points": _ring(20, 0, 30, 10)},
  ]


def _post_previews(client, scene_uid, payload=None):
  return client.post(
    reverse("osm_tripwire_previews", kwargs={"scene_uid": scene_uid}),
    data=json.dumps({} if payload is None else payload),
    content_type="application/json",
  )


class _OsmTripwireTestBase(TestCase):
  """Superuser login and one geospatial scene with a trs_matrix."""

  def setUp(self):
    self.user = User.objects.create_superuser("test_user", "test_user@intel.com", "testpassword")
    self.scene = Scene.objects.create(
      name="test_scene_geospatial", map_type="geospatial_map", output_lla=True,
      map_corners_lla=MAP_CORNERS_LLA)
    trs_matrix = calculateTRSLocal2LLAFromSurfacePoints(MAP_XYZ_CORNERS, MAP_CORNERS_LLA)
    self.scene.trs_matrix = trs_matrix.tolist() if hasattr(trs_matrix, "tolist") else list(trs_matrix)
    self.scene.save()
    self.client.post(reverse("sign_in"), data={"username": "test_user", "password": "testpassword"})


class TestOsmTripwirePreviews(_OsmTripwireTestBase):
  """Verifies osm-tripwire-previews: types and pairs validation, geometry, auth and error mapping."""

  def test_success_returns_named_grouped_tripwires_with_bearing_and_center(self):
    self.scene.map_bearing = 30.0
    self.scene.save()

    with patch(BUILD_PREVIEWS, return_value=_roi_previews()):
      response = _post_previews(self.client, self.scene.id, {"types": ["road", "pedestrian"]})

    self.assertEqual(response.status_code, 200)
    result = json.loads(response.content)
    self.assertEqual(len(result["tripwires"]), 1)
    tripwire = result["tripwires"][0]
    self.assertEqual(tripwire["name"], "Main St / Sidewalk")
    self.assertEqual(tripwire["group"], "Road -> Pedestrian")
    self.assertEqual(tripwire["type"], "Road -> Pedestrian")
    self.assertEqual(len(tripwire["points"]), 2)
    uuid.UUID(tripwire["uuid"])
    self.assertEqual(result["bearing"], 30.0)
    self.assertEqual(len(result["center"]), 2)
    self.assertTrue(all(isinstance(c, (int, float)) for c in result["center"]))

  def test_three_types_return_tripwires_for_every_touching_pair(self):
    with patch(BUILD_PREVIEWS, return_value=_roi_previews()):
      response = _post_previews(self.client, self.scene.id, {"types": ["road", "pedestrian", "bike"]})

    groups = sorted(t["group"] for t in json.loads(response.content)["tripwires"])
    self.assertEqual(groups, ["Pedestrian -> Bike", "Road -> Pedestrian"])

  def test_explicit_pairs_choose_the_direction(self):
    with patch(BUILD_PREVIEWS, return_value=_roi_previews()):
      response = _post_previews(self.client, self.scene.id, {"pairs": [["pedestrian", "road"]]})

    self.assertEqual(response.status_code, 200)
    (tripwire,) = json.loads(response.content)["tripwires"]
    self.assertEqual(tripwire["group"], "Pedestrian -> Road")
    self.assertEqual(tripwire["name"], "Sidewalk / Main St")

  def test_raw_osm_way_types_are_accepted(self):
    with patch(BUILD_PREVIEWS, return_value=_roi_previews()):
      response = _post_previews(self.client, self.scene.id, {"types": ["residential", "footway"]})

    self.assertEqual(response.status_code, 200)
    (tripwire,) = json.loads(response.content)["tripwires"]
    self.assertEqual(tripwire["group"], "Residential Street -> Walking Path")

  def test_invalid_types_and_pairs_are_rejected_with_400(self):
    invalid_bodies = {
      "missing": {},
      "not a list": {"types": "road"},
      "one entry": {"types": ["road"]},
      "duplicates collapsing to one": {"types": ["road", "road"]},
      "unknown entry": {"types": ["road", "boat"]},
      "non-string": {"types": ["road", 5]},
      "oversize": {"types": ["road", "pedestrian"] + ["footway"] * 11},
      "bad charset": {"types": ["road", "bike; drop"]},
      "overlapping": {"types": ["road", "residential"]},
      "types and pairs": {"types": ["road", "bike"], "pairs": [["road", "bike"]]},
      "pairs not a list": {"pairs": "road"},
      "empty pairs": {"pairs": []},
      "pair with one entry": {"pairs": [["road"]]},
      "pair of the same category": {"pairs": [["road", "road"]]},
      "pair with unknown entry": {"pairs": [["road", "boat"]]},
      "pair with non-string": {"pairs": [["road", 1]]},
      "too many pairs": {"pairs": [["road", "bike"]] * 33},
    }
    with patch(BUILD_PREVIEWS) as build:
      for label, body in invalid_bodies.items():
        with self.subTest(label):
          response = _post_previews(self.client, self.scene.id, body)
          self.assertEqual(response.status_code, 400)
          self.assertIn("error", json.loads(response.content))
    build.assert_not_called()

  def test_non_dict_body_returns_400(self):
    for body in ([], ["road", "pedestrian"], "road", 5):
      with self.subTest(body=body):
        response = _post_previews(self.client, self.scene.id, body)
        self.assertEqual(response.status_code, 400)
        self.assertIn("JSON object", json.loads(response.content)["error"])

  def test_malformed_json_body_returns_400(self):
    response = self.client.post(
      reverse("osm_tripwire_previews", kwargs={"scene_uid": self.scene.id}),
      data="{not json", content_type="application/json")

    self.assertEqual(response.status_code, 400)

  def test_invalid_bounds_return_400(self):
    bad_bounds = [
      {"minX": "oops", "minY": 0, "maxX": 10, "maxY": 10},
      {"minX": 0, "minY": 0, "maxX": 10},
      [0, 0, 10, 10],
      {"minX": 0, "minY": 0, "maxX": float("nan"), "maxY": 10},
    ]
    for bounds in bad_bounds:
      with self.subTest(bounds=bounds):
        response = _post_previews(
          self.client, self.scene.id, {"types": ["road", "pedestrian"], "bounds": bounds})
        self.assertEqual(response.status_code, 400)

  def test_bounds_keeps_partially_overlapping_tripwire_and_drops_disjoint_one(self):
    # The tripwire runs along x=10 from y=0 to y=10.
    partial = {"minX": 9, "minY": 8, "maxX": 12, "maxY": 40}
    disjoint = {"minX": 100, "minY": 100, "maxX": 101, "maxY": 101}

    with patch(BUILD_PREVIEWS, return_value=_roi_previews()):
      kept = _post_previews(
        self.client, self.scene.id, {"types": ["road", "pedestrian"], "bounds": partial})
      dropped = _post_previews(
        self.client, self.scene.id, {"types": ["road", "pedestrian"], "bounds": disjoint})

    (tripwire,) = json.loads(kept.content)["tripwires"]
    ys = sorted(y for _, y in tripwire["points"])
    self.assertAlmostEqual(ys[0], 0, delta=1.01)   # full, unclipped length
    self.assertAlmostEqual(ys[1], 10, delta=1.01)
    self.assertEqual(json.loads(dropped.content)["tripwires"], [])

  def test_scene_without_map_corners_returns_400(self):
    scene = Scene.objects.create(name="no_corners", map_type="geospatial_map", output_lla=True)

    response = _post_previews(self.client, scene.id, {"types": ["road", "pedestrian"]})

    self.assertEqual(response.status_code, 400)
    self.assertIn("map corners", json.loads(response.content)["error"])

  def test_scene_without_trs_matrix_surfaces_the_actionable_message(self):
    scene = Scene.objects.create(
      name="no_trs", map_type="geospatial_map", map_corners_lla=MAP_CORNERS_LLA)

    with patch("manager.osm_roi.osm_query.query_osm_ways_geometry") as query:
      response = _post_previews(self.client, scene.id, {"types": ["road", "pedestrian"]})

    self.assertEqual(response.status_code, 400)
    self.assertIn("trs_matrix", json.loads(response.content)["error"])
    query.assert_not_called()

  def test_unknown_scene_returns_404(self):
    response = _post_previews(
      self.client, "00000000-0000-0000-0000-000000000000", {"types": ["road", "pedestrian"]})

    self.assertEqual(response.status_code, 404)

  def test_malformed_scene_uid_in_path_returns_404(self):
    response = self.client.post(
      "/api/v1/scene/not-a-uuid/osm-tripwire-previews",
      data=json.dumps({"types": ["road", "pedestrian"]}),
      content_type="application/json",
    )

    self.assertEqual(response.status_code, 404)

  def test_osm_roi_error_returns_generic_400(self):
    with patch(BUILD_PREVIEWS, side_effect=OsmRoiError("internal detail")):
      response = _post_previews(self.client, self.scene.id, {"types": ["road", "pedestrian"]})

    self.assertEqual(response.status_code, 400)
    error = json.loads(response.content)["error"]
    self.assertIn("Unable to preview tripwires", error)
    self.assertNotIn("internal detail", error)

  def test_feature_limit_error_asks_for_a_smaller_area(self):
    with patch("manager.osm_roi.osm_query.query_osm_ways_geometry",
               side_effect=FeatureLimitError("Query returned 5000 ways")):
      response = _post_previews(self.client, self.scene.id, {"types": ["road", "pedestrian"]})

    self.assertEqual(response.status_code, 400)
    error = json.loads(response.content)["error"]
    self.assertIn("Select a smaller area", error)
    self.assertNotIn("5000", error)

  def test_osm_query_error_returns_generic_400(self):
    with patch("manager.osm_roi.osm_query.query_osm_ways_geometry",
               side_effect=OsmQueryError("API key missing")):
      response = _post_previews(self.client, self.scene.id, {"types": ["road", "pedestrian"]})

    self.assertEqual(response.status_code, 400)
    error = json.loads(response.content)["error"]
    self.assertIn("Unable to fetch OSM data for tripwire preview", error)
    self.assertNotIn("API key", error)

  def test_tripwire_cap_returns_actionable_400(self):
    previews = [
      {"type": "residential", "name": "Main St", "points": _ring(10, 0, 20, 10)},
      {"type": "footway", "name": "West Walk", "points": _ring(0, 0, 10, 10)},
      {"type": "footway", "name": "East Walk", "points": _ring(20, 0, 30, 10)},
    ]

    with patch.dict("os.environ", {osm_tripwire.MAX_TRIPWIRES_ENV_VAR: "1"}):
      with patch(BUILD_PREVIEWS, return_value=previews):
        response = _post_previews(self.client, self.scene.id, {"types": ["road", "pedestrian"]})

    self.assertEqual(response.status_code, 400)
    self.assertIn("smaller area or fewer categories", json.loads(response.content)["error"])

  def test_unexpected_error_returns_generic_500(self):
    with patch(BUILD_PREVIEWS, side_effect=RuntimeError("secret internals")):
      response = _post_previews(self.client, self.scene.id, {"types": ["road", "pedestrian"]})

    self.assertEqual(response.status_code, 500)
    self.assertNotIn("secret", json.loads(response.content)["error"])

  def test_second_preview_reuses_the_osm_ways_cache(self):
    ways = [{
      "type": "footway",
      "coords": [[MAP_CORNERS_LLA[0][0], MAP_CORNERS_LLA[0][1]],
                 [MAP_CORNERS_LLA[1][0], MAP_CORNERS_LLA[1][1]]],
      "tags": {"highway": "footway"},
    }]

    with patch("manager.osm_roi.osm_query.query_osm_ways_geometry", return_value=ways) as query:
      first = _post_previews(self.client, self.scene.id, {"types": ["road", "pedestrian"]})
      second = _post_previews(self.client, self.scene.id, {"types": ["pedestrian", "bike"]})

    self.assertEqual(first.status_code, 200)
    self.assertEqual(second.status_code, 200)
    query.assert_called_once()

  def test_unauthenticated_request_is_rejected(self):
    self.client.logout()

    response = _post_previews(self.client, self.scene.id, {"types": ["road", "pedestrian"]})

    self.assertEqual(response.status_code, 403)

  def test_non_superuser_is_rejected(self):
    User.objects.create_user("regular_user", "regular@intel.com", "testpassword")
    self.client.logout()
    self.client.post(reverse("sign_in"), data={"username": "regular_user", "password": "testpassword"})

    with patch(BUILD_PREVIEWS) as build:
      response = _post_previews(self.client, self.scene.id, {"types": ["road", "pedestrian"]})

    self.assertEqual(response.status_code, 403)
    build.assert_not_called()


class TestOsmTripwireCategories(_OsmTripwireTestBase):
  """Verifies the category discovery endpoint."""

  def _get(self):
    return self.client.get(reverse("osm_tripwire_categories"))

  def test_lists_presets_way_types_and_limits(self):
    response = self._get()

    self.assertEqual(response.status_code, 200)
    result = json.loads(response.content)
    self.assertEqual([c["key"] for c in result["categories"]], ["road", "pedestrian", "bike"])
    road = result["categories"][0]
    self.assertEqual(road["label"], "Road")
    self.assertIn("residential", road["way_types"])
    self.assertIn("footway", result["way_types"])
    self.assertEqual(result["limits"]["max_pairs"], osm_tripwire.MAX_TRIPWIRE_PAIRS)
    self.assertEqual(result["limits"]["max_types"], osm_tripwire.MAX_TRIPWIRE_CATEGORIES)

  def test_reports_the_configured_tripwire_cap(self):
    with patch.dict("os.environ", {osm_tripwire.MAX_TRIPWIRES_ENV_VAR: "42"}):
      result = json.loads(self._get().content)

    self.assertEqual(result["limits"]["max_tripwires"], 42)

  def test_regular_user_can_read(self):
    User.objects.create_user("regular_user", "regular@intel.com", "testpassword")
    self.client.logout()
    self.client.post(reverse("sign_in"), data={"username": "regular_user", "password": "testpassword"})

    self.assertEqual(self._get().status_code, 200)

  def test_unauthenticated_request_is_rejected(self):
    self.client.logout()

    self.assertEqual(self._get().status_code, 403)

  def test_post_is_not_allowed(self):
    response = self.client.post(reverse("osm_tripwire_categories"))

    self.assertEqual(response.status_code, 405)


class TestOsmTripwires(_OsmTripwireTestBase):
  """Verifies osm-tripwires persists posted tripwires without touching other tripwires."""

  def setUp(self):
    super().setUp()
    self.existing = Tripwire.objects.create(scene=self.scene, name="manual_trip")
    TripwirePoint.objects.create(tripwire=self.existing, x=0, y=0, sequence=0)
    TripwirePoint.objects.create(tripwire=self.existing, x=1, y=1, sequence=1)

  def _post(self, payload, scene_uid=None):
    return self.client.post(
      reverse("osm_tripwires", kwargs={"scene_uid": scene_uid or self.scene.id}),
      data=json.dumps(payload),
      content_type="application/json",
    )

  def test_accept_creates_tripwires_and_leaves_existing_ones_untouched(self):
    new_uuid = str(uuid.uuid4())

    response = self._post({"tripwires": [{
      "uuid": new_uuid, "name": "Main St / Sidewalk", "type": "Road -> Pedestrian",
      "points": [[10, 0], [10, 10]],
    }]})

    self.assertEqual(response.status_code, 200)
    result = json.loads(response.content)
    self.assertEqual(result["created"], [{"uuid": new_uuid, "name": "Main St / Sidewalk"}])
    created = Tripwire.objects.get(uuid=new_uuid)
    self.assertEqual(created.scene_id, self.scene.id)
    self.assertEqual(created.tripwire_type, "Road -> Pedestrian")
    # Additive-only: unlike the form save, the existing tripwire must survive.
    self.assertTrue(Tripwire.objects.filter(pk=self.existing.pk).exists())
    self.assertEqual(Tripwire.objects.filter(scene=self.scene).count(), 2)

  def test_accept_preserves_point_order(self):
    points = [[9, 9], [-3, 4]]  # descending x: not the order id or coordinates would give by accident

    response = self._post({"tripwires": [{"points": points}]})

    created = Tripwire.objects.get(uuid=json.loads(response.content)["created"][0]["uuid"])
    self.assertEqual(
      [(p.x, p.y, p.sequence) for p in created.points.order_by("sequence", "id")],
      [(9, 9, 0), (-3, 4, 1)])
    stored = [t for t in json.loads(self.scene.tripwireJSON()) if t["uuid"] == str(created.uuid)]
    self.assertEqual(stored[0]["points"], [[9, 9], [-3, 4]])

  def test_accept_defaults_missing_name_and_type_and_generates_uuid(self):
    response = self._post({"tripwires": [{"points": [[0, 0], [5, 5]]}]})

    self.assertEqual(response.status_code, 200)
    created = json.loads(response.content)["created"][0]
    tripwire = Tripwire.objects.get(uuid=created["uuid"])
    self.assertEqual(tripwire.name, f"tripwire_{tripwire.uuid}")
    self.assertEqual(tripwire.tripwire_type, "")

  def test_accept_takes_the_preview_response_shape(self):
    with patch(BUILD_PREVIEWS, return_value=_roi_previews()):
      preview = _post_previews(self.client, self.scene.id, {"types": ["road", "pedestrian"]})
    previewed = json.loads(preview.content)["tripwires"]

    response = self._post({"tripwires": previewed})

    self.assertEqual(response.status_code, 200)
    created = Tripwire.objects.get(uuid=previewed[0]["uuid"])
    self.assertEqual(created.name, previewed[0]["name"])
    self.assertEqual(created.tripwire_type, previewed[0]["type"])
    self.assertEqual(
      [[p.x, p.y] for p in created.points.order_by("sequence", "id")], previewed[0]["points"])

  def test_accept_sends_one_batched_update_notification(self):
    with patch("manager.views.sendUpdateCommand") as send:
      with self.captureOnCommitCallbacks(execute=True) as callbacks:
        response = self._post({"tripwires": [
          {"points": [[0, 0], [1, 1]]}, {"points": [[2, 2], [3, 3]]}, {"points": [[4, 4], [5, 5]]},
        ]})

    self.assertEqual(response.status_code, 200)
    self.assertEqual(len(callbacks), 1)
    send.assert_called_once_with(scene_id=self.scene.id)

  def test_accept_requires_nonempty_tripwires_list(self):
    for body in ({"tripwires": []}, {"tripwires": "x"}, {}, [], {"rois": [{"points": [[0, 0], [1, 1]]}]}):
      with self.subTest(body=body):
        self.assertEqual(self._post(body).status_code, 400)

  def test_accept_rejects_invalid_points(self):
    for points in ([[0, 0]], [], [[0, 0], [1]], [[0, 0], ["a", 1]], [[0, 0], [1, float("nan")]], None):
      with self.subTest(points=points):
        response = self._post({"tripwires": [{"points": points}]})
        self.assertEqual(response.status_code, 400)
    self.assertEqual(Tripwire.objects.filter(scene=self.scene).count(), 1)

  def test_accept_rejects_non_object_entries(self):
    self.assertEqual(self._post({"tripwires": ["x"]}).status_code, 400)

  def test_accept_rejects_malformed_json_body(self):
    response = self.client.post(
      reverse("osm_tripwires", kwargs={"scene_uid": self.scene.id}),
      data="{not json", content_type="application/json")

    self.assertEqual(response.status_code, 400)

  def test_accept_creates_nothing_when_one_entry_is_invalid(self):
    response = self._post({"tripwires": [
      {"points": [[0, 0], [1, 1]], "name": "good"},
      {"points": [[0, 0]], "name": "bad"},
    ]})

    self.assertEqual(response.status_code, 400)
    self.assertEqual(Tripwire.objects.filter(scene=self.scene).count(), 1)

  def test_accept_rejects_unknown_scene(self):
    response = self._post(
      {"tripwires": [{"points": [[0, 0], [1, 1]]}]}, scene_uid="00000000-0000-0000-0000-000000000000")

    self.assertEqual(response.status_code, 404)

  def test_unauthenticated_accept_is_rejected(self):
    self.client.logout()

    self.assertEqual(self._post({"tripwires": [{"points": [[0, 0], [1, 1]]}]}).status_code, 403)

  def test_non_superuser_accept_is_rejected(self):
    User.objects.create_user("regular_user", "regular@intel.com", "testpassword")
    self.client.logout()
    self.client.post(reverse("sign_in"), data={"username": "regular_user", "password": "testpassword"})

    self.assertEqual(self._post({"tripwires": [{"points": [[0, 0], [1, 1]]}]}).status_code, 403)

  def test_accept_rejects_uuid_of_existing_tripwire_without_changes(self):
    response = self._post({"tripwires": [
      {"points": [[7, 7], [8, 8]], "name": "new"},
      {"uuid": str(self.existing.uuid), "points": [[5, 5], [6, 6]], "name": "overwritten"},
    ]})

    self.assertEqual(response.status_code, 409)
    self.assertIn(str(self.existing.uuid), json.loads(response.content)["existing"])
    self.existing.refresh_from_db()
    self.assertEqual(self.existing.name, "manual_trip")
    self.assertEqual([(p.x, p.y) for p in self.existing.points.order_by("sequence")], [(0, 0), (1, 1)])
    self.assertEqual(Tripwire.objects.filter(scene=self.scene).count(), 1)

  def test_accept_rejects_duplicate_uuids_in_request(self):
    dup = "11111111-1111-1111-1111-111111111111"

    response = self._post({"tripwires": [
      {"uuid": dup, "points": [[0, 0], [1, 1]]},
      {"uuid": dup.upper(), "points": [[2, 2], [3, 3]]},
    ]})

    self.assertEqual(response.status_code, 400)
    self.assertEqual(Tripwire.objects.filter(scene=self.scene).count(), 1)

  def test_accept_rejects_overlong_name_or_type(self):
    limits = {"name": Tripwire._meta.get_field("name").max_length,
              "type": Tripwire._meta.get_field("tripwire_type").max_length}
    for field, limit in limits.items():
      with self.subTest(field=field, too_long=True):
        response = self._post({"tripwires": [{"points": [[0, 0], [1, 1]], field: "x" * (limit + 1)}]})
        self.assertEqual(response.status_code, 400)
      with self.subTest(field=field, too_long=False):
        response = self._post({"tripwires": [{"points": [[0, 0], [1, 1]], field: "x" * limit}]})
        self.assertEqual(response.status_code, 200)
    self.assertEqual(Tripwire.objects.filter(scene=self.scene).count(), 3)
