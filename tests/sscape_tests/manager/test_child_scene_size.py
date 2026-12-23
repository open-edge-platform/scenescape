# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from manager.serializers import ChildSceneSerializer
from scene_common.geospatial_hierarchy import GeospatialHierarchyError


def _link(child):
  return SimpleNamespace(child=child)


def _child_size_field():
  return ChildSceneSerializer().fields["child_size_m"]


def test_child_size_m_is_extent_of_child_map_corners():
  corners = np.array([
      [0.0, 0.0, 0.0],
      [49.96, 0.0, 0.0],
      [49.96, 50.13, 0.0],
      [0.0, 50.13, 0.0],
  ])
  with patch("manager.serializers.scene_local_xyz_corners", return_value=corners) as mock_corners:
    size = _child_size_field().to_representation(_link(child=object()))

  mock_corners.assert_called_once()
  assert size == [49.96, 50.13]


def test_child_size_m_is_none_without_child_scene():
  with patch("manager.serializers.scene_local_xyz_corners") as mock_corners:
    size = _child_size_field().to_representation(_link(child=None))

  mock_corners.assert_not_called()
  assert size is None


def test_child_size_m_is_none_when_child_map_is_missing():
  with patch(
      "manager.serializers.scene_local_xyz_corners",
      side_effect=GeospatialHierarchyError("no map"),
  ):
    size = _child_size_field().to_representation(_link(child=object()))

  assert size is None
