#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import threading
import time

import pytest

from scene_common.mqtt import PubSub
from scene_common.timestamp import get_iso_time
from tests.utils.profiles import SCENE_PERSIST_SUB_ATTR
from tests.utils.scene_ready import wait_for_tracker_ready
from tests.utils.spec import AUTH_CONTROLLER, FuncTestSpec

SCENESCAPE_SPEC = FuncTestSpec(
  profile=SCENE_PERSIST_SUB_ATTR,
  auth=AUTH_CONTROLLER,
)

CAMERA_ID = "ptrack-plate"
PLATE = "ABC1234"
CAR_BBOX = {"x": 50, "y": 200, "width": 150, "height": 100}
OTHER_CAR_BBOX = {"x": 400, "y": 200, "width": 150, "height": 100}
MARKER_BBOX = {"x": 700, "y": 200, "width": 150, "height": 100}
FRAME_INTERVAL_S = 0.1
FRAMES_WITH_PLATE = 20
FRAMES_WITHOUT_PLATE = 30
OUTPUT_TIMEOUT_S = 20


class SceneOutput:
  """! Collects the car objects the Scene Controller publishes for one scene."""

  def __init__(self, pubsub, scene_uid):
    self._pubsub = pubsub
    self._topic = PubSub.formatTopic(PubSub.DATA_SCENE, scene_id=scene_uid, thing_type="car")
    self._lock = threading.Lock()
    self._frames = []

  def __enter__(self):
    self._pubsub.addCallback(self._topic, self._on_message)
    return self

  def __exit__(self, *exc):
    self._pubsub.removeCallback(self._topic)

  def _on_message(self, _client, _userdata, message):
    try:
      objects = json.loads(message.payload.decode("utf-8")).get("objects", [])
    except (ValueError, UnicodeDecodeError):
      return
    with self._lock:
      self._frames.append(objects)

  def objects(self):
    with self._lock:
      return [obj for frame in self._frames for obj in frame]

  def frames(self):
    with self._lock:
      return list(self._frames)

  def clear(self):
    with self._lock:
      self._frames.clear()

  def wait_for(self, predicate, timeout=OUTPUT_TIMEOUT_S):
    """! Returns the first collected object matching predicate within timeout, else None."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
      for obj in self.objects():
        if predicate(obj):
          return obj
      time.sleep(0.2)
    return None

  def distinct_id_sets(self):
    """! The distinct sets of track ids (shortened) seen across collected frames."""
    with self._lock:
      return sorted({tuple(sorted(obj.get("id", "?")[:8] for obj in frame)) for frame in self._frames})

  def wait_for_frame(self, predicate, timeout=OUTPUT_TIMEOUT_S):
    """! Returns the first scene-output object list matching predicate, else None."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
      with self._lock:
        frames = list(self._frames)
      for frame in frames:
        if predicate(frame):
          return frame
      time.sleep(0.2)
    return None


@pytest.fixture
def mqtt_client(params):
  """! Connected PubSub client with its network loop running."""
  client = PubSub(params["auth"], None, params["rootcert"], params["broker_url"],
                  port=int(params["broker_port"]), keepalive=60)
  client.connect()
  client.loopStart()
  deadline = time.monotonic() + 10
  while not client.isConnected() and time.monotonic() < deadline:
    time.sleep(0.1)
  assert client.isConnected(), "Failed to connect to the MQTT broker"
  yield client
  client.loopStop()
  client.disconnect()


def make_car(car_id, bbox, plate=None):
  """! Builds a car detection, with license_plate OCR under metadata when plate is given."""
  car = {"id": car_id, "category": "car", "bounding_box_px": bbox}
  if plate is not None:
    car["metadata"] = {"license_plate": {
      "label": plate, "model_name": "test-ocr", "confidence": 0.9, "text": plate}}
  return car


def publish_frames(client, camera_id, cars, count):
  """! Publishes count frames of the given car detections at the camera frame rate."""
  topic = PubSub.formatTopic(PubSub.DATA_CAMERA, camera_id=camera_id)
  for _ in range(count):
    frame = {"id": camera_id, "timestamp": get_iso_time(), "rate": 1 / FRAME_INTERVAL_S,
             "objects": {"car": cars}}
    client.publish(topic, json.dumps(frame))
    time.sleep(FRAME_INTERVAL_S)


def persisted_plate(obj):
  """! The license_plate attributes persisted on a published object, or None."""
  return (obj.get("persistent_data") or {}).get("license_plate")


def check_persistence(client, params, scene_factory):
  """! Runs the persistence scenario.
  @return   str                     What went wrong, or None when the plate persisted as expected.
  """
  scene_uid = scene_factory("PersistAlongTrack", cameras=[CAMERA_ID])["uid"]
  if not wait_for_tracker_ready(params, scene_uid, camera_id=CAMERA_ID):
    return "the tracker never produced scene output"

  with SceneOutput(client, scene_uid) as output:
    publish_frames(client, CAMERA_ID,
                   [make_car(1, CAR_BBOX, PLATE), make_car(2, OTHER_CAR_BBOX)],
                   FRAMES_WITH_PLATE)
    if not output.wait_for(lambda obj: True):
      return "the cars were never tracked, so the detections were not accepted"
    tracked = output.wait_for(lambda obj: persisted_plate(obj) is not None)
    if tracked is None:
      return "the cars were tracked but the license plate never appeared in persistent_data"
    if persisted_plate(tracked) != {"text": PLATE}:
      return f"only the configured sub-attribute should persist: {tracked.get('persistent_data')}"
    track_id = tracked["id"]
    tracks_with_plate = {obj["id"] for obj in output.objects()}

    # Dropout phase includes a third car so post-clear output can be distinguished from
    # in-flight with-plate messages that still name only the original two tracks.
    output.clear()
    publish_frames(client, CAMERA_ID,
                   [make_car(1, CAR_BBOX), make_car(2, OTHER_CAR_BBOX),
                    make_car(3, MARKER_BBOX)],
                   FRAMES_WITHOUT_PLATE)
    dropout_frame = output.wait_for_frame(
      lambda objs: (any(obj.get("id") == track_id for obj in objs)
                    and any(obj.get("id") not in tracks_with_plate for obj in objs)))
    if dropout_frame is None:
      return ("no scene output from the no-plate phase was observed "
              f"original track {track_id[:8]}, id sets seen: {output.distinct_id_sets()}")
    marker_track_id = next(obj["id"] for obj in dropout_frame
                           if obj.get("id") not in tracks_with_plate)
    marker_frames = [frame for frame in output.frames()
                     if any(obj.get("id") == marker_track_id for obj in frame)]

  if not marker_frames:
    return "the dropout-phase marker track was not retained in collected scene output"
  for frame in marker_frames:
    tracked_objects = [obj for obj in frame if obj.get("id") == track_id]
    if not tracked_objects:
      return f"track {track_id} was lost in a frame containing the marker track"
    if any(persisted_plate(obj) != {"text": PLATE} for obj in tracked_objects):
      return ("the license plate did not persist along the track in a frame containing "
              f"the marker: {[persisted_plate(obj) for obj in tracked_objects]}")
    others = [obj for obj in frame if obj.get("id") != track_id]
    if len(others) < 2:
      return "the second car or dropout-phase marker car was not tracked"
    if any(persisted_plate(obj) is not None for obj in others):
      return ("the license plate leaked to another track in a frame containing the marker: "
              f"{[persisted_plate(obj) for obj in others]}")
  return None


@pytest.mark.test_name("NEX-T10584")
def test_attribute_persistence_along_track(mqtt_client, params, scene_factory, result_recorder):
  """
  ## Name
  Attribute persistence along track

  ## Objective
  Verify that a configured metadata attribute persists along the track: the
  metadata.license_plate text of a car stays on the track in the scene output
  after the pipeline stops reporting it, and never reaches another track.

  ## Labels
  - Functional
  - Tracking
  - Attribute Persistence
  - MQTT

  ## Steps
  1. Start the Scene Controller with persist_attributes {"car": [{"license_plate": "text"}]}.
  2. Wait until the tracker is live on a scene of its own.
  3. Publish detections of two cars, only the first with metadata.license_plate OCR.
  4. Assert the first car's scene output carries persistent_data.license_plate.text and no other license plate field.
  5. Keep publishing both cars without any license plate result, plus a third marker car.
  6. Wait for scene output that includes the original track and the new marker track.
  7. In every collected frame containing the marker, assert the first car keeps the same
    track and the license plate text in persistent_data.
  8. In those frames, assert the other tracks never have a license plate in persistent_data.
  """
  problem = check_persistence(mqtt_client, params, scene_factory)
  assert problem is None, f"The license plate did not persist: {problem}"
  result_recorder.success()
