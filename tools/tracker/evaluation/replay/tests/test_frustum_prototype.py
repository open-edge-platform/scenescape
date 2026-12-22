# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests of the experimental frustum depth prototypes."""

import importlib.util
import json
import math
import struct
from pathlib import Path

import numpy as np
import pytest

from replay.experimental.frustum_prototype import (
  B4_PRIOR, PEDESTRIAN_PRIOR, VARIANTS, Camera, FixSet, Mesh, build_measurement, frustum_depth,
)

NUMPY_REFERENCE = (Path(__file__).resolve().parents[5] / "spatial_performance_primitives" / "frustum_gaussian"
                   / "python" / "frustum_gaussian" / "_pure.py")
SPHERE_PRIOR = (1.0, 1.0, 1.0, 0.4, 0.4, 0.4)


def _camera(pitch_deg=0.0, position=(0.0, 0.0, 0.0)):
  """Camera looking along world +y, pitched down; fx 350, 640 x 480 as in the Rolling Terrain dataset."""
  pitch = math.radians(pitch_deg)
  forward = np.array([0.0, math.cos(pitch), -math.sin(pitch)])
  right = np.array([1.0, 0.0, 0.0])
  rotation = np.column_stack((right, np.cross(forward, right), forward))
  return Camera(rotation, np.array(position, dtype=float), 350.0, 350.0, 320.0, 240.0, 640.0, 480.0)


def _sphere_box(camera, centre, radius):
  """Exact pixel box of a sphere: the tangent planes through the camera x and y axes."""
  local = camera.rotation.T @ (np.asarray(centre, dtype=float) - camera.position)

  def limits(offset, focal, principal):
    angle = math.atan2(offset, local[2])
    half = math.asin(radius / math.hypot(offset, local[2]))
    return focal * math.tan(angle - half) + principal, focal * math.tan(angle + half) + principal

  (u_min, u_max), (v_min, v_max) = limits(local[0], camera.fx, camera.cx), limits(local[1], camera.fy, camera.cy)
  return [u_min, v_min, u_max, v_max]


def _cylinder_box(camera, foot, height, diameter):
  angles = np.linspace(0.0, 2.0 * np.pi, 360, endpoint=False)
  ring = 0.5 * diameter * np.column_stack((np.cos(angles), np.sin(angles), np.zeros_like(angles)))
  pixels = camera.project(np.vstack((foot + ring, foot + [0.0, 0.0, height] + ring)))
  return [*pixels.min(axis=0), *pixels.max(axis=0)]


@pytest.mark.skipif(not NUMPY_REFERENCE.is_file(), reason="frustum_gaussian numpy reference not available")
@pytest.mark.parametrize("axis_aware", [False, True])
def test_todays_depth_equals_the_numpy_reference(axis_aware):
  spec = importlib.util.spec_from_file_location("frustum_gaussian_pure", NUMPY_REFERENCE)
  reference = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(reference)
  camera = _camera()
  boxes = np.array([[189, 159, 214, 236], [300, 200, 340, 330], [500, 60, 530, 150]], dtype=float)

  expected = reference.project_frustum_batch_numpy(
    boxes, np.array([camera.fx, camera.fy, camera.cx, camera.cy]), np.array([camera.width, camera.height]),
    np.tile(PEDESTRIAN_PRIOR, (len(boxes), 1)), axis_aware=axis_aware)

  for index, box in enumerate(boxes):
    depth, sigma = frustum_depth(box, camera, FixSet(axis_aware=axis_aware))
    assert depth == pytest.approx(expected["depth_est"][index], rel=1e-5)
    assert sigma == pytest.approx(expected["depth_sigma"][index], rel=1e-5)


@pytest.mark.parametrize("axis_aware", [False, True])
def test_b1_recovers_the_range_of_an_off_axis_sphere(axis_aware):
  camera = _camera()
  angle = math.radians(35.0)
  distance = 6.0
  box = _sphere_box(camera, [distance * math.sin(angle), distance * math.cos(angle), 0.0], 0.5)

  today, _ = frustum_depth(box, camera, FixSet(axis_aware=axis_aware, prior=SPHERE_PRIOR))
  fixed, _ = frustum_depth(box, camera, FixSet(b1=True, axis_aware=axis_aware, prior=SPHERE_PRIOR))

  assert today < 0.92 * distance
  assert fixed == pytest.approx(distance, rel=0.01)


def test_b2_recovers_an_upright_cylinder_in_a_pitched_camera():
  camera = _camera(pitch_deg=20.0, position=(0.0, 0.0, 4.0))
  foot = np.array([3.5, 5.0, 1.0])
  distance = np.linalg.norm(foot + [0.0, 0.0, 0.85] - camera.position)
  box = _cylinder_box(camera, foot, 1.70, 0.55)

  without, _ = frustum_depth(box, camera, VARIANTS["b1_b3"])
  corrected, _ = frustum_depth(box, camera, VARIANTS["b1_b3_b2"])

  assert without < 0.95 * distance
  assert corrected == pytest.approx(distance, rel=0.02)


def test_wider_width_sigma_moves_the_depth_toward_the_height_axis():
  camera = _camera(pitch_deg=20.0, position=(0.0, 0.0, 4.0))
  foot = np.array([3.5, 5.0, 1.0])
  distance = np.linalg.norm(foot + [0.0, 0.0, 0.85] - camera.position)
  box = _cylinder_box(camera, foot, 1.70, 0.36)  # narrower than the 0.55 m prior

  narrow, _ = frustum_depth(box, camera, VARIANTS["b1_b3"])
  wide, _ = frustum_depth(box, camera, FixSet(b1=True, axis_aware=True, prior=B4_PRIOR))

  assert abs(wide - distance) < abs(narrow - distance)


def test_measurement_covariance_is_symmetric_and_positive_definite():
  measurement = build_measurement(_camera(), [189, 159, 214, 236], VARIANTS["b1_b3"])

  assert measurement.depth_source == "frustum"
  assert np.allclose(measurement.covariance, measurement.covariance.T)
  assert np.all(np.linalg.eigvalsh(measurement.covariance) > 0.0)
  assert measurement.ray @ measurement.covariance[:3, :3] @ measurement.ray == pytest.approx(
    measurement.depth_sigma ** 2)


def _ground(size=50.0):
  corners = np.array([[-size, -size, 0.0], [size, -size, 0.0], [size, size, 0.0], [-size, size, 0.0]])
  return Mesh(np.array([corners[[0, 1, 2]], corners[[0, 2, 3]]]))


def test_mesh_foot_measurement_stands_on_the_mesh():
  camera = _camera(pitch_deg=20.0, position=(0.0, 0.0, 4.0))
  foot = np.array([1.0, 6.0, 0.0])
  box = _cylinder_box(camera, foot, 1.70, 0.36)

  measurement = build_measurement(camera, box, VARIANTS["b5"], _ground())

  assert measurement.depth_source == "mesh_foot"
  assert measurement.mean[2] == pytest.approx(0.85)
  assert np.linalg.norm(measurement.mean[:2] - foot[:2]) < 0.25
  assert measurement.ray @ measurement.covariance[:3, :3] @ measurement.ray == pytest.approx(0.15 ** 2)


def test_mesh_foot_falls_back_to_the_frustum_when_the_ray_misses():
  camera = _camera(pitch_deg=20.0, position=(0.0, 0.0, 4.0))
  box = _cylinder_box(camera, np.array([1.0, 6.0, 0.0]), 1.70, 0.36)

  measurement = build_measurement(camera, box, VARIANTS["b5"], _ground(size=1.0))

  assert measurement.depth_source == "frustum"


def test_occlusion_guard_drops_a_box_behind_a_near_surface():
  camera = _camera(pitch_deg=20.0, position=(0.0, 0.0, 4.0))
  box = _cylinder_box(camera, np.array([1.0, 6.0, 0.0]), 1.70, 0.36)
  wall = Mesh(np.array([[[-20.0, 2.0, -20.0], [20.0, 2.0, -20.0], [0.0, 2.0, 40.0]]]))

  assert build_measurement(camera, box, VARIANTS["b1_b3_b2_guard"], wall) is None
  assert build_measurement(camera, box, VARIANTS["b1_b3_b2"], wall) is not None


def test_mesh_reads_a_binary_gltf_file(tmp_path):
  vertices = np.array([[0, 0, 0], [4, 0, 0], [0, 4, 0]], dtype=np.float32)
  indices = np.array([0, 1, 2], dtype=np.uint16)
  binary = vertices.tobytes() + indices.tobytes() + b"\x00\x00"
  document = json.dumps({
    "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
    "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3},
                  {"bufferView": 1, "componentType": 5123, "count": 3}],
    "bufferViews": [{"byteOffset": 0}, {"byteOffset": vertices.nbytes}],
  }).encode()
  document += b" " * (-len(document) % 4)
  path = tmp_path / "triangle.glb"
  path.write_bytes(struct.pack("<4sII", b"glTF", 2, 28 + len(document) + len(binary))
                   + struct.pack("<I4s", len(document), b"JSON") + document
                   + struct.pack("<I4s", len(binary), b"BIN\x00") + binary)

  mesh = Mesh.from_glb(path)

  assert mesh.cast(np.array([1.0, 1.0, 5.0]), np.array([0.0, 0.0, -1.0])) == pytest.approx(5.0)
  assert mesh.cast(np.array([5.0, 5.0, 5.0]), np.array([0.0, 0.0, -1.0])) == math.inf
