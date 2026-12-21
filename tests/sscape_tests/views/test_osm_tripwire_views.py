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


# Previews sit at y 40..50, inside the fixture scene's default query-area bounds (about y 14..86).


def _roi_previews():
  """A road with a sidewalk on its east side and a bike path beyond the sidewalk."""
  return [
    {"type": "residential", "name": "Main St", "points": _ring(0, 40, 10, 50)},
    {"type": "footway", "name": "Sidewalk", "points": _ring(10, 40, 20, 50)},
    {"type": "cycleway", "name": "Bike Lane", "points": _ring(20, 40, 30, 50)},
  ]


def _post_previews(client, scene_uid, payload=None):
  return client.post(
    reverse("osm_tripwire_previews", kwargs={"scene_uid": scene_uid}),
    data=json.dumps({} if payload is None else payload),
    content_type="application/json",
  )


def _post_json(client, url, body, raw=False):
  """POST a JSON body, or the body string as is when raw (for malformed JSON)."""
  return client.post(url, data=body if raw else json.dumps(body), content_type="application/json")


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

  def test_success_returns_named_grouped_tripwires(self):
    cases = [
      ("types", {"types": ["road", "pedestrian"]},
       [("Road -> Pedestrian", "Main St / Sidewalk")]),
      ("three types give every touching pair", {"types": ["road", "pedestrian", "bike"]},
       [("Pedestrian -> Bike", "Sidewalk / Bike Lane"), ("Road -> Pedestrian", "Main St / Sidewalk")]),
      ("explicit pairs choose the direction", {"pairs": [["pedestrian", "road"]]},
       [("Pedestrian -> Road", "Sidewalk / Main St")]),
      ("raw OSM way types", {"types": ["residential", "footway"]},
       [("Residential Street -> Walking Path", "Main St / Sidewalk")]),
    ]
    for label, payload, expected in cases:
      with self.subTest(label), patch(BUILD_PREVIEWS, return_value=_roi_previews()):
        response = _post_previews(self.client, self.scene.id, payload)

        self.assertEqual(response.status_code, 200)
        result = json.loads(response.content)
        tripwires = result["tripwires"]
        self.assertEqual(sorted((t["group"], t["name"]) for t in tripwires), expected)
        for tripwire in tripwires:
          self.assertEqual(tripwire["type"], tripwire["group"])
          self.assertEqual(len(tripwire["points"]), 2)
          uuid.UUID(tripwire["uuid"])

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

  def test_malformed_body_returns_400(self):
    url = reverse("osm_tripwire_previews", kwargs={"scene_uid": self.scene.id})
    bodies = [([], False), (["road", "pedestrian"], False), ("road", False), (5, False), ("{not json", True)]
    for body, raw in bodies:
      with self.subTest(body=body):
        response = _post_json(self.client, url, body, raw)
        self.assertEqual(response.status_code, 400)
        self.assertIn("valid JSON" if raw else "JSON object", json.loads(response.content)["error"])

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
    # The tripwire runs along x=10 from y=40 to y=50.
    partial = {"minX": 9, "minY": 45, "maxX": 12, "maxY": 80}
    disjoint = {"minX": 100, "minY": 100, "maxX": 101, "maxY": 101}

    with patch(BUILD_PREVIEWS, return_value=_roi_previews()):
      kept = _post_previews(
        self.client, self.scene.id, {"types": ["road", "pedestrian"], "bounds": partial})
      dropped = _post_previews(
        self.client, self.scene.id, {"types": ["road", "pedestrian"], "bounds": disjoint})

    (tripwire,) = json.loads(kept.content)["tripwires"]
    self.assertEqual(tripwire["name"], "Main St / Sidewalk")
    self.assertEqual(json.loads(dropped.content)["tripwires"], [])

  def test_overlap_filter_and_reserved_names_with_far_previews(self):
    far = [
      {"type": "residential", "name": "Far Road", "points": _ring(300, 300, 310, 310)},
      {"type": "footway", "name": "Far Walk", "points": _ring(310, 300, 320, 310)},
    ]
    cases = [
      ("default area keeps the crossing tripwire", None, [], "Main St / Sidewalk"),
      ("explicit bounds keep the crossing tripwire",
       {"minX": 9, "minY": 45, "maxX": 12, "maxY": 80}, [], "Main St / Sidewalk"),
      ("scene tripwire names are avoided", None, ["Main St / Sidewalk"], "Main St / Sidewalk-2"),
    ]
    for label, bounds, existing, expected_name in cases:
      with self.subTest(label):
        Tripwire.objects.filter(scene=self.scene).delete()
        for name in existing:
          Tripwire.objects.create(scene=self.scene, name=name, tripwire_type="Road -> Pedestrian")
        payload = {"types": ["road", "pedestrian"]}
        if bounds is not None:
          payload["bounds"] = bounds

        with patch(BUILD_PREVIEWS, return_value=_roi_previews() + far):
          response = _post_previews(self.client, self.scene.id, payload)

        self.assertEqual(response.status_code, 200)
        (tripwire,) = json.loads(response.content)["tripwires"]
        self.assertEqual(tripwire["name"], expected_name)
        self.assertEqual({tuple(p) for p in tripwire["points"]}, {(10, 40), (10, 50)})

  def test_scene_missing_prerequisites_returns_400(self):
    cases = [
      ("no map corners", {"output_lla": True}, "map corners"),
      ("no trs_matrix", {"map_corners_lla": MAP_CORNERS_LLA}, "trs_matrix"),
    ]
    for label, fields, message in cases:
      scene = Scene.objects.create(name=label, map_type="geospatial_map", **fields)
      with self.subTest(label), patch("manager.osm_roi.osm_query.query_osm_ways_geometry") as query:
        response = _post_previews(self.client, scene.id, {"types": ["road", "pedestrian"]})

        self.assertEqual(response.status_code, 400)
        self.assertIn(message, json.loads(response.content)["error"])
        query.assert_not_called()

  def test_unknown_scene_returns_404(self):
    unknown = "00000000-0000-0000-0000-000000000000"
    previews_body = {"types": ["road", "pedestrian"]}
    cases = [
      ("previews, unknown scene", reverse("osm_tripwire_previews", kwargs={"scene_uid": unknown}), previews_body),
      ("previews, malformed scene uid", "/api/v1/scene/not-a-uuid/osm-tripwire-previews", previews_body),
      ("accept, unknown scene", reverse("osm_tripwires", kwargs={"scene_uid": unknown}),
       {"tripwires": [{"points": [[0, 0], [1, 1]]}]}),
    ]
    for label, url, body in cases:
      with self.subTest(label):
        self.assertEqual(_post_json(self.client, url, body).status_code, 404)

  def test_errors_are_mapped_without_leaking_internals(self):
    query = "manager.osm_roi.osm_query.query_osm_ways_geometry"
    capped_previews = [
      {"type": "residential", "name": "Main St", "points": _ring(10, 40, 20, 50)},
      {"type": "footway", "name": "West Walk", "points": _ring(0, 40, 10, 50)},
      {"type": "footway", "name": "East Walk", "points": _ring(20, 40, 30, 50)},
    ]
    cases = [
      ("OsmRoiError", BUILD_PREVIEWS, {"side_effect": OsmRoiError("internal detail")}, {},
       400, "Unable to preview tripwires", "internal detail"),
      ("FeatureLimitError", query, {"side_effect": FeatureLimitError("Query returned 5000 ways")}, {},
       400, "Select a smaller area", "5000"),
      ("OsmQueryError", query, {"side_effect": OsmQueryError("API key missing")}, {},
       400, "Unable to fetch OSM data for tripwire preview", "API key"),
      ("tripwire cap", BUILD_PREVIEWS, {"return_value": capped_previews}, {osm_tripwire.MAX_TRIPWIRES_ENV_VAR: "1"},
       400, "smaller area or fewer categories", None),
      ("unexpected error", BUILD_PREVIEWS, {"side_effect": RuntimeError("secret internals")}, {},
       500, None, "secret"),
    ]
    for label, target, mock_kwargs, env, status, expected, leaked in cases:
      with self.subTest(label), patch.dict("os.environ", env), patch(target, **mock_kwargs):
        response = _post_previews(self.client, self.scene.id, {"types": ["road", "pedestrian"]})

        self.assertEqual(response.status_code, status)
        error = json.loads(response.content)["error"]
        if expected:
          self.assertIn(expected, error)
        if leaked:
          self.assertNotIn(leaked, error)

  def test_each_preview_queries_unclipped_ways_without_caching_them(self):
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
    self.assertEqual(query.call_count, 2)
    for call in query.call_args_list:
      self.assertIs(call.kwargs["clip"], False)
    self.scene.refresh_from_db()
    self.assertIsNone(self.scene.osm_ways_cache)


class TestOsmTripwireCategories(_OsmTripwireTestBase):
  """Verifies the category discovery endpoint."""

  def test_lists_presets_way_types_and_the_configured_limits(self):
    with patch.dict("os.environ", {osm_tripwire.MAX_TRIPWIRES_ENV_VAR: "42"}):
      response = self.client.get(reverse("osm_tripwire_categories"))

    self.assertEqual(response.status_code, 200)
    result = json.loads(response.content)
    self.assertEqual([c["key"] for c in result["categories"]], ["road", "pedestrian", "bike", "other"])
    road = result["categories"][0]
    self.assertEqual(road["label"], "Road")
    self.assertIn("residential", road["way_types"])
    self.assertIn("footway", result["way_types"])
    self.assertEqual(result["limits"], {
      "min_types": osm_tripwire.MIN_TRIPWIRE_CATEGORIES,
      "max_types": osm_tripwire.MAX_TRIPWIRE_CATEGORIES,
      "max_pairs": osm_tripwire.MAX_TRIPWIRE_PAIRS,
      "max_tripwires": 42,
    })


class TestOsmTripwireAccess(_OsmTripwireTestBase):
  """Verifies who may call the previews, categories and accept endpoints."""

  def test_access_by_user_kind(self):
    User.objects.create_user("regular_user", "regular@intel.com", "testpassword")
    endpoints = {
      "previews": ("post", reverse("osm_tripwire_previews", kwargs={"scene_uid": self.scene.id}),
                   {"types": ["road", "pedestrian"]}),
      "categories": ("get", reverse("osm_tripwire_categories"), None),
      "accept": ("post", reverse("osm_tripwires", kwargs={"scene_uid": self.scene.id}),
                 {"tripwires": [{"points": [[0, 0], [1, 1]]}]}),
    }
    expected = {
      "anonymous": {"previews": 403, "categories": 403, "accept": 403},
      "regular user": {"previews": 403, "categories": 200, "accept": 403},
    }

    self.assertEqual(self.client.post(endpoints["categories"][1]).status_code, 405)
    self.client.logout()
    with patch(BUILD_PREVIEWS) as build:
      for who, statuses in expected.items():
        if who == "regular user":
          self.client.post(reverse("sign_in"), data={"username": "regular_user", "password": "testpassword"})
        for name, (method, url, body) in endpoints.items():
          with self.subTest(f"{name} as {who}"):
            if method == "get":
              response = self.client.get(url)
            else:
              response = _post_json(self.client, url, body)
            self.assertEqual(response.status_code, statuses[name])
    build.assert_not_called()
    self.assertFalse(Tripwire.objects.filter(scene=self.scene).exists())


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
    with patch(BUILD_PREVIEWS, return_value=_roi_previews()):
      preview = _post_previews(self.client, self.scene.id, {"types": ["road", "pedestrian"]})
    previewed = json.loads(preview.content)["tripwires"][0]
    explicit_uuid = str(uuid.uuid4())
    points = [[9, 9], [-3, 4]]  # descending x: not the order id or coordinates would give by accident

    response = self._post({"tripwires": [
      {"uuid": explicit_uuid, "name": "Gate", "type": "Road -> Pedestrian", "points": [[10, 0], [10, 10]]},
      {"points": points},
      previewed,
    ]})

    self.assertEqual(response.status_code, 200)
    created = json.loads(response.content)["created"]
    self.assertEqual(len(created), 3)
    self.assertEqual(created[0], {"uuid": explicit_uuid, "name": "Gate"})
    explicit = Tripwire.objects.get(uuid=explicit_uuid)
    self.assertEqual(explicit.scene_id, self.scene.id)
    self.assertEqual(explicit.tripwire_type, "Road -> Pedestrian")
    # Missing name and type are defaulted and a uuid is generated.
    defaulted = Tripwire.objects.get(uuid=created[1]["uuid"])
    self.assertEqual(defaulted.name, f"tripwire_{defaulted.uuid}")
    self.assertEqual(defaulted.tripwire_type, "")
    self.assertEqual(
      [(p.x, p.y, p.sequence) for p in defaulted.points.order_by("sequence", "id")],
      [(9, 9, 0), (-3, 4, 1)])
    stored = [t for t in json.loads(self.scene.tripwireJSON()) if t["uuid"] == str(defaulted.uuid)]
    self.assertEqual(stored[0]["points"], points)
    # The preview response shape is accepted as is.
    from_preview = Tripwire.objects.get(uuid=previewed["uuid"])
    self.assertEqual(from_preview.name, previewed["name"])
    self.assertEqual(from_preview.tripwire_type, previewed["type"])
    self.assertEqual(
      [[p.x, p.y] for p in from_preview.points.order_by("sequence", "id")], previewed["points"])
    # Additive-only: unlike the form save, the existing tripwire must survive.
    self.assertTrue(Tripwire.objects.filter(pk=self.existing.pk).exists())
    self.assertEqual(Tripwire.objects.filter(scene=self.scene).count(), 4)

  def test_accept_sends_one_batched_update_notification(self):
    with patch("manager.views.sendUpdateCommand") as send:
      with self.captureOnCommitCallbacks(execute=True) as callbacks:
        response = self._post({"tripwires": [
          {"points": [[0, 0], [1, 1]]}, {"points": [[2, 2], [3, 3]]}, {"points": [[4, 4], [5, 5]]},
        ]})

    self.assertEqual(response.status_code, 200)
    self.assertEqual(len(callbacks), 1)
    send.assert_called_once_with(scene_id=self.scene.id)

  def test_accept_rejects_invalid_bodies_and_creates_nothing(self):
    valid = {"points": [[0, 0], [1, 1]]}
    url = reverse("osm_tripwires", kwargs={"scene_uid": self.scene.id})
    bodies = {
      "empty tripwires list": {"tripwires": []},
      "tripwires not a list": {"tripwires": "x"},
      "missing tripwires": {},
      "body is a list": [],
      "wrong key": {"rois": [valid]},
      "entry not an object": {"tripwires": ["x"]},
      "one point": {"tripwires": [{"points": [[0, 0]]}]},
      "no points": {"tripwires": [{"points": []}]},
      "point with one coordinate": {"tripwires": [{"points": [[0, 0], [1]]}]},
      "non-numeric coordinate": {"tripwires": [{"points": [[0, 0], ["a", 1]]}]},
      "nan coordinate": {"tripwires": [{"points": [[0, 0], [1, float("nan")]]}]},
      "points is null": {"tripwires": [{"points": None}]},
      "one invalid entry after a valid one": {"tripwires": [
        {**valid, "name": "good"}, {"points": [[0, 0]], "name": "bad"}]},
      "malformed JSON": "{not json",
    }
    for label, body in bodies.items():
      with self.subTest(label):
        self.assertEqual(_post_json(self.client, url, body, raw=isinstance(body, str)).status_code, 400)
        self.assertEqual(Tripwire.objects.filter(scene=self.scene).count(), 1)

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


class TestSceneGeometryTripwires(_OsmTripwireTestBase):
  """Verifies the scene geometry batch keeps tripwire type, point order and length limits."""

  def _post(self, tripwires):
    url = reverse("scene_geometry_batch", kwargs={"scene_uid": self.scene.id})
    return _post_json(self.client, url, {"rois": [], "tripwires": tripwires})

  def _seed_tripwire(self, points, tripwire_type="Road -> Pedestrian"):
    tripwire = Tripwire.objects.create(scene=self.scene, name="gate", tripwire_type=tripwire_type)
    for sequence, (x, y) in enumerate(points):
      TripwirePoint.objects.create(tripwire=tripwire, x=x, y=y, sequence=sequence)
    return tripwire

  def test_saved_tripwire_keeps_its_type(self):
    client_uuid = str(uuid.uuid4())
    response = self._post([{"uuid": client_uuid, "title": "gate",
                            "type": "Road -> Pedestrian", "points": [[0, 0], [1, 1]]}])
    self.assertEqual(response.status_code, 200)
    server_uuid = json.loads(response.content)["trip_ids"][client_uuid]
    self.assertEqual(Tripwire.objects.get(uuid=server_uuid).tripwire_type, "Road -> Pedestrian")

  def test_payload_without_type_keeps_stored_type(self):
    tripwire = self._seed_tripwire([(0, 0), (1, 1)])
    response = self._post([{"uuid": str(tripwire.uuid), "title": "gate",
                            "points": [[0, 0], [1, 1]]}])
    self.assertEqual(response.status_code, 200)
    tripwire.refresh_from_db()
    self.assertEqual(tripwire.tripwire_type, "Road -> Pedestrian")

  def test_moving_first_endpoint_keeps_direction(self):
    tripwire = self._seed_tripwire([(0, 0), (10, 0)])
    response = self._post([{"uuid": str(tripwire.uuid), "title": "gate",
                            "type": "Road -> Pedestrian", "points": [[2, 0], [10, 0]]}])
    self.assertEqual(response.status_code, 200)
    stored = next(t for t in json.loads(self.scene.tripwireJSON())
                  if t["uuid"] == str(tripwire.uuid))
    self.assertEqual(stored["points"], [[2, 0], [10, 0]])
    sequences = list(tripwire.points.order_by("sequence", "id").values_list("sequence", flat=True))
    self.assertEqual(sequences, [0, 1])

  def test_overlong_type_is_rejected(self):
    limit = Tripwire._meta.get_field("tripwire_type").max_length
    response = self._post([{"uuid": str(uuid.uuid4()), "title": "gate",
                            "type": "x" * (limit + 1), "points": [[0, 0], [1, 1]]}])
    self.assertEqual(response.status_code, 400)
    self.assertFalse(Tripwire.objects.filter(scene=self.scene).exists())

  def test_duplicate_titles_in_batch_are_saved_with_unique_names(self):
    limit = Tripwire._meta.get_field("name").max_length
    long_title = "x" * limit
    response = self._post([
      {"uuid": str(uuid.uuid4()), "title": "Main St", "points": [[0, 0], [1, 1]]},
      {"uuid": str(uuid.uuid4()), "title": "Main St", "points": [[2, 2], [3, 3]]},
      {"uuid": str(uuid.uuid4()), "title": "Main St-2", "points": [[4, 4], [5, 5]]},
      {"uuid": str(uuid.uuid4()), "title": long_title, "points": [[6, 6], [7, 7]]},
      {"uuid": str(uuid.uuid4()), "title": long_title, "points": [[8, 8], [9, 9]]},
    ])
    self.assertEqual(response.status_code, 200)
    names = list(Tripwire.objects.filter(scene=self.scene).values_list("name", flat=True))
    self.assertEqual(len(names), 5)
    self.assertEqual(len(set(names)), 5)
    self.assertTrue(all(len(name) <= limit for name in names))
