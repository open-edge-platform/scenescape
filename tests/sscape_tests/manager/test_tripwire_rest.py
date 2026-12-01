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

  def test_create_returns_and_stores_the_type(self):
    typed = self._create(name="typed", tripwire_type="Road -> Pedestrian")
    untyped = self._create(name="untyped")
    blank = self._create(name="blank", tripwire_type="")

    self.assertEqual(typed.status_code, 201)
    self.assertEqual(typed.data["tripwire_type"], "Road -> Pedestrian")
    self.assertEqual(Tripwire.objects.get(uuid=typed.data["uid"]).tripwire_type, "Road -> Pedestrian")
    for response in (untyped, blank):
      self.assertEqual(response.status_code, 201)
      self.assertEqual(response.data["tripwire_type"], "")
    self.assertNotIn("roi_type", typed.data)

  def test_name_and_type_length_limits(self):
    for field, limit in (("name", 200), ("tripwire_type", 150)):
      with self.subTest(field):
        Tripwire.objects.all().delete()
        self.assertEqual(Tripwire._meta.get_field(field).max_length, limit)

        ok = self._create(**{"name": "ok", field: "x" * limit})
        too_long = self._create(**{"name": "long", field: "x" * (limit + 1)})

        self.assertEqual(ok.status_code, 201)
        self.assertEqual(too_long.status_code, 400)
        self.assertIn(field, too_long.data)
        self.assertEqual(Tripwire.objects.filter(scene=self.scene).count(), 1)

  def test_non_string_type_is_rejected(self):
    for value in ([], {"a": 1}):
      with self.subTest(value=value):
        self.assertEqual(self._create(tripwire_type=value).status_code, 400)

  def test_update_type(self):
    created = self._create(tripwire_type="old", points=[[9, 9], [-3, 4]]).data

    only_type = self._call("post", {"tripwire_type": "new"}, uid=created["uid"])

    self.assertEqual(only_type.status_code, 200)
    self.assertEqual(only_type.data["tripwire_type"], "new")
    self.assertEqual(only_type.data["name"], "trip")
    self.assertEqual([list(p) for p in only_type.data["points"]], [[9, 9], [-3, 4]])

    renamed = self._call("put", {"name": "renamed"}, uid=created["uid"])

    self.assertEqual(renamed.status_code, 200)
    self.assertEqual(renamed.data["tripwire_type"], "new")

    too_long = self._call("post", {"tripwire_type": "t" * 151}, uid=created["uid"])

    self.assertEqual(too_long.status_code, 400)
    self.assertEqual(Tripwire.objects.get(uuid=created["uid"]).tripwire_type, "new")

  def test_points_keep_their_order_after_replacement(self):
    created = self._create(points=[[0, 0], [10, 0]]).data

    self._call("post", {"points": [[0, 5], [10, 0]]}, uid=created["uid"])
    response = self._call("get", uid=created["uid"])

    self.assertEqual([list(p) for p in response.data["points"]], [[0, 5], [10, 0]])
