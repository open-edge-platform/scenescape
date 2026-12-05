# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Scenes created without an explicit use_tracker keep tracking enabled."""

import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient


@pytest.fixture
def client(db):
  admin = User.objects.create_superuser("tracker_admin", "t@example.com", "x")
  api = APIClient()
  api.force_authenticate(user=admin)
  return api


@pytest.mark.parametrize("fmt", ["multipart", "json"])
def test_create_without_use_tracker_defaults_to_true(client, fmt):
  response = client.post("/api/v1/scene", {"name": f"tracker-{fmt}"}, format=fmt)
  assert response.status_code == 201, response.content
  assert response.json()["use_tracker"] is True


def test_explicit_false_is_respected_on_create(client):
  response = client.post(
    "/api/v1/scene", {"name": "tracker-off", "use_tracker": False}, format="json")
  assert response.status_code == 201, response.content
  from manager.models import Scene
  assert Scene.objects.get(name="tracker-off").use_tracker is False
