# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Single-region save keeps the scene's other regions intact."""

import uuid

import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from manager.models import Region, Scene

SQUARE = [[0, 0], [10, 0], [10, 10]]


@pytest.fixture
def client(db):
  admin = User.objects.create_superuser("region_admin", "r@example.com", "x")
  api = APIClient()
  api.force_authenticate(user=admin)
  return api


def _region_body(title, client_uuid=None, points=SQUARE):
  return {
    "uuid": client_uuid or "",
    "title": title,
    "points": points,
    "volumetric": False,
    "height": 1,
    "buffer_size": 0,
    "type": "other",
  }


def _post_region(client, scene, body):
  return client.post(f"/api/v1/scene/{scene.pk}/region", body, format="json")


def test_saving_one_region_keeps_other_regions(client):
  scene = Scene.objects.create(name="region-keep")
  dock = _post_region(client, scene, _region_body("Dock"))
  assert dock.status_code == 200, dock.content

  yard = _post_region(client, scene, _region_body("Yard"))
  assert yard.status_code == 200, yard.content

  names = sorted(Region.objects.filter(scene=scene).values_list("name", flat=True))
  assert names == ["Dock", "Yard"]


def test_resaving_region_by_client_uuid_updates_in_place(client):
  scene = Scene.objects.create(name="region-update")
  client_uuid = str(uuid.uuid4())
  first = _post_region(client, scene, _region_body("Dock", client_uuid))
  assert first.status_code == 200, first.content
  server_uuid = first.json()["roi_ids"][client_uuid]
  assert server_uuid == client_uuid

  _post_region(client, scene, _region_body("Dock renamed", client_uuid))

  assert Region.objects.filter(scene=scene).count() == 1
  assert Region.objects.get(scene=scene).name == "Dock renamed"


def test_title_clash_with_other_region_is_suffixed(client):
  scene = Scene.objects.create(name="region-clash")
  _post_region(client, scene, _region_body("Dock"))

  response = _post_region(client, scene, _region_body("Dock"))

  assert response.status_code == 200, response.content
  names = sorted(Region.objects.filter(scene=scene).values_list("name", flat=True))
  assert names == ["Dock", "Dock-2"]


def test_invalid_points_are_rejected_without_writing(client):
  scene = Scene.objects.create(name="region-bad")

  response = _post_region(client, scene, _region_body("Bad", points=[[0, 0]]))

  assert response.status_code == 400, response.content
  assert not Region.objects.filter(scene=scene).exists()


def test_unknown_scene_returns_404(client):
  response = client.post(
    f"/api/v1/scene/{uuid.uuid4()}/region", _region_body("Dock"), format="json")

  assert response.status_code == 404, response.content
