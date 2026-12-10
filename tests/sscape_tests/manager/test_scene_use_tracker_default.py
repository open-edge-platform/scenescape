# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Scenes created without an explicit use_tracker keep tracking enabled."""

import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from manager.models import Scene
from scene_common.scenescape import SceneLoader


@pytest.fixture
def client(db):
  admin = User.objects.create_superuser("tracker_admin", "t@example.com", "x")
  api = APIClient()
  api.force_authenticate(user=admin)
  return api


@pytest.fixture(autouse=True)
def clear_scene_loader():
  SceneLoader.scenes.clear()
  yield
  SceneLoader.scenes.clear()


@pytest.mark.parametrize("fmt", ["multipart", "json"])
def test_create_without_use_tracker_defaults_to_true(client, fmt):
  response = client.post("/api/v1/scene", {"name": f"tracker-{fmt}"}, format=fmt)
  assert response.status_code == 201, response.content
  assert response.json()["use_tracker"] is True


def test_explicit_false_is_respected_on_create(client):
  response = client.post(
    "/api/v1/scene", {"name": "tracker-off", "use_tracker": False}, format="json")
  assert response.status_code == 201, response.content
  assert Scene.objects.get(name="tracker-off").use_tracker is False


def test_use_tracker_false_syncs_to_cached_runtime(client):
  """Positive: disabling tracking updates an already-cached SceneLoader."""
  scene = Scene.objects.create(name="tracker-runtime", use_tracker=True)
  runtime = scene.scenescapeScene
  assert runtime.use_tracker is True

  response = client.post(
    f"/api/v1/scene/{scene.pk}", {"use_tracker": False}, format="json")
  assert response.status_code == 200, response.content
  assert Scene.objects.get(pk=scene.pk).use_tracker is False
  assert runtime.use_tracker is False


def test_output_lla_false_syncs_to_cached_runtime(client):
  """Positive: disabling geospatial output updates a cached SceneLoader."""
  scene = Scene.objects.create(name="lla-runtime", output_lla=True)
  runtime = scene.scenescapeScene
  assert runtime.output_lla is True

  response = client.post(
    f"/api/v1/scene/{scene.pk}", {"output_lla": False}, format="json")
  assert response.status_code == 200, response.content
  assert Scene.objects.get(pk=scene.pk).output_lla is False
  assert runtime.output_lla is False


def test_partial_update_without_use_tracker_leaves_runtime_unchanged(client):
  """Negative: omitting use_tracker must not force the cache back to True."""
  scene = Scene.objects.create(name="tracker-omit", use_tracker=False)
  runtime = scene.scenescapeScene
  assert runtime.use_tracker is False

  response = client.post(
    f"/api/v1/scene/{scene.pk}", {"name": "tracker-omit-renamed"}, format="json")
  assert response.status_code == 200, response.content
  assert Scene.objects.get(pk=scene.pk).use_tracker is False
  assert runtime.use_tracker is False
