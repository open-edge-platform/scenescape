# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""REST tripwire serializer: tripwire_type and point order, through the ManageThing view."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from manager.api import ManageThing
from manager.models import Scene, Tripwire


class TripwireRestTests(TestCase):

  def setUp(self):
    self.admin = get_user_model().objects.create_superuser("rest_admin", "a@intel.com", "pw")
    self.scene = Scene.objects.create(name="rest_scene")
    self.factory = APIRequestFactory()

  def _call(self, method, data=None, uid=None):
    request = getattr(self.factory, method)("/api/v1/tripwire", data, format="json")
    force_authenticate(request, user=self.admin)
    with patch("manager.models.sendUpdateCommand"):
      return ManageThing.as_view()(request, thing_type="tripwire", uid=uid)

  def _create(self, **extra):
    body = {"name": "trip", "scene": str(self.scene.id), "points": [[0, 0], [1, 0]], **extra}
    return self._call("post", body)

  def test_create_with_type_returns_and_stores_it(self):
    response = self._create(tripwire_type="Road -> Pedestrian")

    self.assertEqual(response.status_code, 201)
    self.assertEqual(response.data["tripwire_type"], "Road -> Pedestrian")
    self.assertEqual(Tripwire.objects.get(uuid=response.data["uid"]).tripwire_type, "Road -> Pedestrian")

  def test_create_without_type_defaults_to_empty(self):
    response = self._create()

    self.assertEqual(response.status_code, 201)
    self.assertEqual(response.data["tripwire_type"], "")

  def test_blank_type_is_accepted(self):
    response = self._create(tripwire_type="")

    self.assertEqual(response.status_code, 201)
    self.assertEqual(response.data["tripwire_type"], "")

  def test_name_length_limit_matches_the_model(self):
    limit = Tripwire._meta.get_field("name").max_length

    ok = self._create(name="n" * limit)
    too_long = self._create(name="n" * (limit + 1))

    self.assertEqual(limit, 200)
    self.assertEqual(ok.status_code, 201)
    self.assertEqual(too_long.status_code, 400)
    self.assertIn("name", too_long.data)

  def test_type_length_limit(self):
    ok = self._create(name="ok", tripwire_type="t" * 150)
    too_long = self._create(name="long", tripwire_type="t" * 151)

    self.assertEqual(ok.status_code, 201)
    self.assertEqual(too_long.status_code, 400)
    self.assertIn("tripwire_type", too_long.data)
    self.assertFalse(Tripwire.objects.filter(name="long").exists())

  def test_non_string_type_is_rejected(self):
    for value in ([], {"a": 1}):
      with self.subTest(value=value):
        self.assertEqual(self._create(tripwire_type=value).status_code, 400)

  def test_partial_update_changes_only_the_type(self):
    created = self._create(tripwire_type="old", points=[[9, 9], [-3, 4]]).data

    response = self._call("post", {"tripwire_type": "new"}, uid=created["uid"])

    self.assertEqual(response.status_code, 200)
    self.assertEqual(response.data["tripwire_type"], "new")
    self.assertEqual(response.data["name"], "trip")
    self.assertEqual([list(p) for p in response.data["points"]], [[9, 9], [-3, 4]])

  def test_partial_update_without_type_keeps_it(self):
    created = self._create(tripwire_type="keep").data

    response = self._call("put", {"name": "renamed"}, uid=created["uid"])

    self.assertEqual(response.status_code, 200)
    self.assertEqual(response.data["tripwire_type"], "keep")

  def test_update_rejects_too_long_type_and_keeps_the_old_one(self):
    created = self._create(tripwire_type="keep").data

    response = self._call("post", {"tripwire_type": "t" * 151}, uid=created["uid"])

    self.assertEqual(response.status_code, 400)
    self.assertEqual(Tripwire.objects.get(uuid=created["uid"]).tripwire_type, "keep")

  def test_points_keep_their_order_after_replacement(self):
    created = self._create(points=[[0, 0], [10, 0]]).data

    self._call("post", {"points": [[0, 5], [10, 0]]}, uid=created["uid"])
    response = self._call("get", uid=created["uid"])

    self.assertEqual([list(p) for p in response.data["points"]], [[0, 5], [10, 0]])

  def test_roi_type_is_not_a_tripwire_field(self):
    response = self._create()

    self.assertNotIn("roi_type", response.data)
