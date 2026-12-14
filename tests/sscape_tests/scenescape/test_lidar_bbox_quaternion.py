# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Unit checks for LiDAR bbox yaw quaternion packing."""

import importlib.util
import json
import math
from pathlib import Path
from zipfile import ZipFile

import pytest

_PUBLISHER = (
  Path(__file__).resolve().parents[3]
  / "sample_data"
  / "lidar_intersection"
  / "lidar_publisher.py"
)


def _load_lidar_publisher():
  spec = importlib.util.spec_from_file_location("lidar_publisher_under_test", _PUBLISHER)
  module = importlib.util.module_from_spec(spec)
  # Avoid executing MQTT/GStreamer side effects: only load by running file is OK
  # because module-level code is imports + constants (no connect).
  spec.loader.exec_module(module)
  return module


@pytest.fixture(scope="module")
def lidar_publisher():
  return _load_lidar_publisher()


@pytest.fixture(scope="module")
def bbox3d_to_quaternion(lidar_publisher):
  return lidar_publisher.bbox3d_to_quaternion


@pytest.mark.parametrize("yaw", [
  -math.pi,
  -math.pi / 2.0,
  -0.5,
  0.0,
  0.5,
  math.pi / 2.0,
  math.pi - 1e-3,
])
def test_bbox3d_to_quaternion_is_xyzw_y_rotation_matching_velodyne_yaw(bbox3d_to_quaternion, yaw):
  q = bbox3d_to_quaternion(yaw)
  assert len(q) == 4
  assert abs(q[0]) < 1e-9 and abs(q[2]) < 1e-9
  # Scenescape / scipy xyzw: conjugate of Velodyne Rz is Ry(-yaw) packing [0,-sin,0,cos]
  recovered = -2.0 * math.atan2(q[1], q[3])
  recovered = (recovered + math.pi) % (2 * math.pi) - math.pi
  expected = (yaw + math.pi) % (2 * math.pi) - math.pi
  assert recovered == pytest.approx(expected, abs=1e-5)


def test_bbox3d_to_quaternion_not_legacy_w_first_packing(bbox3d_to_quaternion):
  """Legacy bug packed [qw, -qz, 0, 0]; valid xyzw for yaw=0 is identity-ish [0,0,0,1]."""
  q = bbox3d_to_quaternion(0.0)
  assert q[3] == pytest.approx(1.0 - 1e-7, abs=1e-6) or q[3] == pytest.approx(1.0, abs=1e-6)
  assert abs(q[0]) < 1e-6 and abs(q[1]) < 1e-6 and abs(q[2]) < 1e-6


def test_build_lidar_message_publishes_raw_detector_yaw(lidar_publisher):
  """Publisher must not apply modality-specific yaw heuristics."""
  raw = {
    "objects": [{
      "label": "vehicle",
      "confidence": 0.9,
      "bbox_3d": {"x": 1.0, "y": 0.0, "z": 0.0, "l": 4.0, "w": 2.0, "h": 1.5, "yaw": 0.75},
    }],
  }
  msg = lidar_publisher.build_lidar_message(raw, None, 10.0)
  q = msg["objects"]["vehicle"][0]["rotation"]
  recovered = -2.0 * math.atan2(q[1], q[3])
  recovered = (recovered + math.pi) % (2 * math.pi) - math.pi
  assert recovered == pytest.approx(0.75, abs=1e-5)


def test_pointpillars_worker_maps_classes_and_box_centers():
  spec = importlib.util.spec_from_file_location("pointpillars_worker", _PUBLISHER.with_name("pointpillars_worker.py"))
  worker = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(worker)
  result = {
    "lidar_bboxes": [[1, 2, -2, 1.5, 4, 2, 0.75]] * 5,
    "labels": [2, 1, 0, 7, 2],
    "scores": [0.9, 0.8, 0.9, 0.9, 0.2],
  }

  objects = worker.detection_message(result, 0.7)["objects"]

  assert [obj["label"] for obj in objects] == ["vehicle", "cyclist"]
  assert objects[0]["bbox_3d"] == {
    "x": 1.0, "y": 2.0, "z": -1.0, "w": 1.5, "l": 4.0, "h": 2.0, "yaw": 0.75,
  }


def test_intersection_camera_calibration_matches_frame_resolution():
  with ZipFile(_PUBLISHER.parent / "LidarIntersection-scene-import.zip") as archive:
    scene = json.loads(archive.read("LidarIntersection.json"))
  camera = next(item for item in scene["cameras"] if item["uid"] == "intersection-cam1")
  assert camera["resolution"] == [1920, 1080]
  points = camera["transforms"][:len(camera["transforms"]) * 2 // 5]
  assert all(0 <= x < 1920 and 0 <= y < 1080 for x, y in zip(points[::2], points[1::2]))
