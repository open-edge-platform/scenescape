# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Service harness for the observation_conditioning backends (design §5.9, D3).

The same ProcessDetections requests go to an in-process gRPC server on the rolling-terrain scene:
the real GLB from the media root, real frustum_gaussian projection and the dataset's person
detections, in FULL, AUTO and FRUSTUM_ONLY with project_to_map, on the dataset cameras and on a
scaled camera (an affine pose). The reference backend's responses and the native backend's agree
field by field: statuses and depth sources exactly, numbers within the parity tolerances (§5.5).
"""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

import grpc
import numpy as np
import pytest
from google.protobuf.descriptor import FieldDescriptor

import observation_conditioning
from observation_conditioning.amodal_reasoner import AmodalReasoner as ReferenceReasoner
from observation_processor import server as service
from observation_processor.grpc_api import observation_processor_pb2 as pb
from observation_processor.grpc_api import observation_processor_pb2_grpc as pb_grpc
from observation_processor.grpc_tls import bind_server_port
from observation_processor.scene_provider import SceneProvider

REPO_ROOT = Path(__file__).resolve().parents[3]
TERRAIN_DIR = REPO_ROOT / "tests" / "system" / "metric" / "rolling_terrain_dataset"
RTOL = 1e-6  # design §5.5
ATOL = 1e-9
SCENE_ID = "rolling-terrain"
DETECTIONS_PER_REQUEST = 16
FLOAT_TYPES = (FieldDescriptor.CPPTYPE_FLOAT, FieldDescriptor.CPPTYPE_DOUBLE)


class APIResult(dict):
  """RESTResult equivalent: the record plus statusCode."""

  def __init__(self, value):
    super().__init__(value)
    self.statusCode = 200


def _records():
  """Manager records of the dataset: scene, cameras (plus a scaled one) and the person asset."""
  config = json.loads((TERRAIN_DIR / "scene_config.json").read_text())
  scene = {"uid": SCENE_ID, "name": config["name"], "map": f"/media/{config['map']}"}
  cameras = []
  for name, sensor in config["sensors"].items():
    fx, fy, cx, cy = sensor["intrinsics"]
    extrinsics = sensor["extrinsics"]
    cameras.append({
      "uid": name, "name": name, "intrinsics": {"fx": fx, "fy": fy, "cx": cx, "cy": cy},
      "translation": extrinsics["translation"], "rotation": extrinsics["rotation"],
      "scale": extrinsics["scale"], "resolution": [int(sensor["width"]), int(sensor["height"])],
      "distortion": sensor["distortion"],
    })
  # A camera scale makes the Observation Processor's camera pose affine (pose_mat_from_pose).
  cameras.append({**cameras[0], "uid": "cam_front_left_scaled", "name": "cam_front_left_scaled",
                  "scale": [1.25, 1.25, 1.25]})
  assets = [{"name": "person", "x_size": 0.55, "y_size": 0.55, "z_size": 1.7}]
  return scene, cameras, assets


def _boxes(camera):
  """Person boxes of the dataset camera behind `camera`, one per frame."""
  source = camera.removesuffix("_scaled")
  boxes = []
  for line in (TERRAIN_DIR / f"{source}.json").read_text().splitlines():
    if line.strip():
      people = json.loads(line)["objects"].get("person", [])
      boxes += [person["bounding_box_px"] for person in people]
  return boxes


def _request(camera, mode, boxes, project_to_map, diagnostics):
  request = pb.ProcessDetectionsRequest(scene_id=SCENE_ID, camera_id=camera, mode=mode,
                                        include_diagnostics=diagnostics)
  request.timestamp.seconds = 1763392869
  for index, box in enumerate(boxes):
    detection = request.detections.add(
      detection_id=f"{camera}-{index}", category="person",
      bounding_box_px=pb.BoundingBoxPx(x=box["x"], y=box["y"], width=box["width"],
                                       height=box["height"]))
    if project_to_map is not None:
      detection.project_to_map = project_to_map(index)
  return request


def _requests():
  """Per camera: FULL, AUTO with every other detection on the map, FRUSTUM_ONLY on the map."""
  _, cameras, _ = _records()
  requests = []
  for camera in (record["uid"] for record in cameras):
    boxes = _boxes(camera)
    stride = len(boxes) // (3 * DETECTIONS_PER_REQUEST)
    batches = [boxes[offset::3 * stride][:DETECTIONS_PER_REQUEST] for offset in range(3)]
    requests += [
      _request(camera, pb.CONDITIONING_MODE_FULL, batches[0], None, True),
      _request(camera, pb.CONDITIONING_MODE_AUTO, batches[1], lambda i: i % 2 == 0, True),
      _request(camera, pb.CONDITIONING_MODE_FRUSTUM_ONLY, batches[2], lambda i: True, False),
    ]
  return requests


REQUESTS = _requests()


def _serve(reasoner_class):
  """Serve REQUESTS with reasoners of `reasoner_class`: (reasoners, sequential, concurrent)."""
  scene, cameras, assets = _records()
  rest = Mock()
  rest.getScenes.return_value = APIResult({"results": [scene]})
  rest.getCameras.return_value = APIResult({"results": cameras})
  rest.getAssets.return_value = APIResult({"results": assets})
  with patch("observation_processor.scene_provider.RESTClient", return_value=rest), \
       patch.dict(observation_conditioning.__dict__, {"AmodalReasoner": reasoner_class}):
    provider = SceneProvider(media_root=str(TERRAIN_DIR))
    provider.warm()
  snapshot = provider.snapshot()
  reasoners = [snapshot.get_reasoner(SCENE_ID, camera["uid"]) for camera in cameras]
  server, _ = service.create_server(service.ObservationProcessorServicer(provider))
  port = bind_server_port(server, 0, insecure=True)
  server.start()
  try:
    with grpc.insecure_channel(f"localhost:{port}") as channel:
      stub = pb_grpc.ObservationProcessorServiceStub(channel)
      sequential = [stub.ProcessDetections(request) for request in REQUESTS]
      with ThreadPoolExecutor(max_workers=4) as pool:
        concurrent = list(pool.map(stub.ProcessDetections, REQUESTS * 2))
  finally:
    server.stop(None)
  return reasoners, sequential, concurrent


def _native_reasoner():
  """The native AmodalReasoner; skipped when the extension is not built, unless required."""
  if os.environ.get(observation_conditioning.BACKEND_ENV, "").strip().lower() == "native":
    from observation_conditioning import _native
  else:
    _native = pytest.importorskip("observation_conditioning._native",
                                  reason="native extension not built")
  return _native.AmodalReasoner


@pytest.fixture(scope="module")
def runs():
  """Responses per backend, served once per module."""
  cache = {}

  def run(backend):
    if backend not in cache:
      cache[backend] = _serve(ReferenceReasoner if backend == "python" else _native_reasoner())
    return cache[backend]
  return run


def _is_repeated(field):
  repeated = getattr(field, "is_repeated", None)  # protobuf >= 6; label is deprecated there
  return repeated if repeated is not None else field.label == FieldDescriptor.LABEL_REPEATED


def assert_messages_match(actual, expected, path):
  """Field by field: the same submessages set, numbers within RTOL / ATOL, the rest equal."""
  for field in expected.DESCRIPTOR.fields:
    name = f"{path}.{field.name}"
    left, right = getattr(actual, field.name), getattr(expected, field.name)
    if field.message_type is not None and _is_repeated(field):
      assert len(left) == len(right), name
      for index, (item, expected_item) in enumerate(zip(left, right)):
        assert_messages_match(item, expected_item, f"{name}[{index}]")
    elif field.message_type is not None:
      assert actual.HasField(field.name) == expected.HasField(field.name), name
      assert_messages_match(left, right, name)
    elif field.cpp_type in FLOAT_TYPES:
      np.testing.assert_allclose(np.asarray(left, dtype=np.float64),
                                 np.asarray(right, dtype=np.float64), rtol=RTOL, atol=ATOL,
                                 err_msg=name)
    elif _is_repeated(field):
      assert list(left) == list(right), name
    else:
      assert left == right, name


@pytest.mark.parametrize("backend", ["python", "native"])
def test_harness_conditions_the_terrain_frames(runs, backend):
  reasoners, responses, _ = runs(backend)
  expected_class = ReferenceReasoner if backend == "python" else _native_reasoner()
  assert all(type(reasoner) is expected_class for reasoner in reasoners)
  sources = {}
  for request, response in zip(REQUESTS, responses):
    assert len(response.measurements) == len(request.detections)
    expected_mode = (pb.CONDITIONING_MODE_FULL if request.mode == pb.CONDITIONING_MODE_AUTO
                     else request.mode)
    assert response.mode == expected_mode
    for detection, entry in zip(request.detections, response.measurements):
      assert entry.detection_id == detection.detection_id
      assert entry.status == pb.MEASUREMENT_STATUS_OK
      sources.setdefault(response.mode, []).append(entry.depth_source)
      if entry.HasField("amodal"):
        sources.setdefault("moved", []).append(
          abs(entry.amodal.depth - entry.frustum.depth_est) > 1e-3)
  full, frustum = sources[pb.CONDITIONING_MODE_FULL], sources[pb.CONDITIONING_MODE_FRUSTUM_ONLY]
  assert set(full) == {pb.DEPTH_SOURCE_AMODAL, pb.DEPTH_SOURCE_MESH_FOOT}
  assert set(frustum) <= {pb.DEPTH_SOURCE_FRUSTUM, pb.DEPTH_SOURCE_MESH_FOOT}
  assert pb.DEPTH_SOURCE_MESH_FOOT in frustum
  # The scene conditions some depths (18 of the 96 move by over 1 mm), not only passes them through.
  assert sum(sources["moved"]) >= len(sources["moved"]) // 10


def test_backends_serve_the_same_responses(runs):
  _, expected, _ = runs("python")
  _, actual, _ = runs("native")
  for index, (left, right) in enumerate(zip(actual, expected)):
    assert_messages_match(left, right, f"request {index} ({REQUESTS[index].camera_id}, "
                                       f"{pb.ConditioningMode.Name(REQUESTS[index].mode)})")


@pytest.mark.parametrize("backend", ["python", "native"])
def test_concurrent_requests_match_sequential_ones(runs, backend):
  _, sequential, concurrent = runs(backend)
  assert concurrent == sequential * 2


def test_startup_logs_the_conditioning_backend():
  with patch.object(service.observation_conditioning, "backend", return_value="native"), \
       patch.object(service.log, "info") as info:
    assert service.conditioning_backend() == "native"
  info.assert_called_once_with(
    "observation-processor-service: observation conditioning backend: native")


def test_startup_stops_on_an_unavailable_backend():
  error = ImportError("OBSERVATION_CONDITIONING_BACKEND=native, but the native extension is "
                      "unavailable")
  with patch.object(service.observation_conditioning, "backend", side_effect=error), \
       pytest.raises(ImportError, match="native extension"):
    service.conditioning_backend()
