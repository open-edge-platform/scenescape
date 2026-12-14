# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from types import SimpleNamespace
from unittest.mock import Mock, patch

from manager.models import Scene


def test_create_runtime_region_with_zero_coordinates_and_radius():
  region = SimpleNamespace(
    sensor_id="sensor-1",
    area="circle",
    map_x=0,
    map_y=0,
    radius=0,
    singleton_type="environmental",
    points=SimpleNamespace(all=lambda: []),
  )
  existing = {}
  with patch("manager.models.ScenescapeRegion") as runtime_region:
    Scene.createScenescapeRegion(None, existing, region)

  runtime_region.assert_called_once_with(
    "sensor-1", "sensor-1",
    {"area": "circle", "center": (0, 0), "radius": 0, "singleton_type": "environmental"},
  )
  assert existing["sensor-1"] is runtime_region.return_value


def test_update_existing_runtime_region():
  points = [SimpleNamespace(x=1, y=2), SimpleNamespace(x=3, y=4)]
  region = SimpleNamespace(
    name="roi", uuid="roi-uuid", points=SimpleNamespace(all=lambda: points),
  )
  runtime_region = Mock()
  existing = {"roi": runtime_region}
  with patch("manager.models.ScenescapeRegion") as create_region:
    Scene.createScenescapeRegion(None, existing, region)

  runtime_region.updatePoints.assert_called_once_with(
    {"area": "poly", "points": [(1, 2), (3, 4)]},
  )
  create_region.assert_not_called()


def test_create_polygon_with_uuid_and_unset_optional_geometry():
  region = SimpleNamespace(
    name="roi", uuid="roi-uuid", map_x=None, radius=None,
    points=SimpleNamespace(all=lambda: [SimpleNamespace(x=1, y=2)]),
  )
  existing = {}
  with patch("manager.models.ScenescapeRegion") as runtime_region:
    Scene.createScenescapeRegion(None, existing, region)

  runtime_region.assert_called_once_with("roi-uuid", "roi", {"area": "poly", "points": [(1, 2)]})
  assert existing["roi"] is runtime_region.return_value


def test_empty_polygon_is_not_created():
  region = SimpleNamespace(name="empty", points=SimpleNamespace(all=lambda: []))
  existing = {}
  with patch("manager.models.ScenescapeRegion") as runtime_region:
    Scene.createScenescapeRegion(None, existing, region)

  runtime_region.assert_not_called()
  assert existing == {}
