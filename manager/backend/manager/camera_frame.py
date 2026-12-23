# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Camera position and pose shift for moving a camera into a child scene frame."""

from types import SimpleNamespace

import cv2

from manager.models import Scene
from scene_common.camera import Camera as ScenescapeCamera
from scene_common.options import EULER, POINT_CORRESPONDENCE, QUATERNION

# Pose layouts that start with the camera translation (x, y, z).
TRANSLATION_FIRST_TYPES = (EULER, QUATERNION)


def camera_position_xy(cam, scale):
  """Scene-meter (x, y) of the camera, or None when its pose is missing or unsupported.

  Matrix poses are not supported and report None, so the camera stays in its scene.
  """
  if not cam.transforms:
    return None
  if cam.transform_type in TRANSLATION_FIRST_TYPES:
    return float(cam.transforms[0]), float(cam.transforms[1])
  if cam.transform_type == POINT_CORRESPONDENCE:
    return _solved_position_xy(cam, scale)
  return None


def shifted_pose(cam, origin):
  """Pose values of cam expressed in a frame whose origin is at origin (x, y) of its own frame."""
  values = [float(value) for value in cam.transforms]
  if cam.transform_type in TRANSLATION_FIRST_TYPES:
    x_indexes = [0]
  else:
    start, stride = _map_point_layout(len(values))
    x_indexes = range(start, len(values), stride)
  for index in x_indexes:
    values[index] -= origin[0]
    values[index + 1] -= origin[1]
  return values


def _map_point_layout(length):
  """(start index, stride) of the map points in a 3D-2D point correspondence array.

  Mirrors CameraPose.arrayToDictionary: 2D pixels first, then map points with z when
  the length divides by 5, otherwise the legacy x, y only layout.
  """
  if length % 5 == 0:
    return (length // 5) * 2, 3
  if length % 4 == 0:
    return length // 2, 2
  raise ValueError("Invalid array length for 3d-2d point correspondence")


def _solved_position_xy(cam, scale):
  info = Scene._cameraRuntimeInfo(cam, SimpleNamespace(scale=scale))
  try:
    camera = ScenescapeCamera(cam.sensor_id, info, resolution=(cam.width, cam.height))
  except (ValueError, IndexError, cv2.error):
    return None
  pose = getattr(camera, 'pose', None)
  if pose is None:
    return None
  return pose.translation.x, pose.translation.y
