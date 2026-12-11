#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Stack-agnostic helpers for the black-box scene-hierarchy tests (H-01 to H-14).

Everything here talks to the system through REST and MQTT only, so the same test
runs against the Scene Controller and against the C++ Tracker.

A child is driven at wire level: the test publishes ``external/{child_uid}/{type}``
itself for a child scene that exists in the Manager but receives no camera data. The
topic is the hierarchy contract, which makes exact inputs possible.
"""

import hashlib
import json
import math
import os
import threading
import time
from collections import namedtuple

import numpy as np

from scene_common.mqtt import PubSub
from scene_common.rest_client import RESTClient
from scene_common.timestamp import get_iso_time
from tests.conftest import DEMO_CAMERA_TRANSFORM_TYPE, DEMO_CAMERA_TRANSFORMS
from tests.utils.camera_boxes import DEMO_CAMERA_INTRINSICS, DEMO_CAMERA_RESOLUTION
from tests.utils.log import get_logger

log = get_logger(__name__)

CATEGORY = "person"
PERSON_SIZE = [0.5, 0.5, 1.85]
CHILD_RATE_HZ = 10.0
DATABASE_TIMEOUT_S = 15
CONNECT_TIMEOUT_S = 10
# Budget for a link, relink or unlink to become observable. It covers a service restart,
# so the same value is valid on both stacks.
LINK_LIVE_TIMEOUT_S = 60
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEMO_SCENE_MAP = "tests/resources/maps/HazardZoneSceneLarge.png"
DEMO_SCENE_SCALE = 100.0

Sample = namedtuple("Sample", "received scene_id kind data topic")


def mqtt_client(params, on_connect=None, on_message=None):
  """Create, connect and start an MQTT client, then wait until it is connected."""
  client = PubSub(params["auth"], None, params["rootcert"], params["broker_url"],
                  int(params["broker_port"]))
  connected = threading.Event()

  def _connected(mqttc, obj, flags, rc):
    if rc == 0:
      if on_connect is not None:
        on_connect(mqttc)
      connected.set()

  client.onConnect = _connected
  if on_message is not None:
    client.onMessage = on_message
  client.connect()
  client.loopStart()
  assert connected.wait(CONNECT_TIMEOUT_S), "MQTT client failed to connect in time"
  return client


def stop_client(client):
  client.loopStop()
  client.disconnect()


def await_database_update(params, change, timeout=DATABASE_TIMEOUT_S):
  """Run *change* (a REST call) and wait for the Manager's CMD_DATABASE announcement."""
  seen = threading.Event()
  topic = PubSub.formatTopic(PubSub.CMD_DATABASE)
  client = mqtt_client(params, on_connect=lambda mqttc: mqttc.addCallback(
    topic, lambda *_: seen.set()))
  try:
    seen.clear()
    result = change()
    assert seen.wait(timeout), "Timed out waiting for the CMD_DATABASE announcement"
    return result
  finally:
    stop_client(client)


class Recorder:
  """Collects the output topics of a set of scenes with their arrival time."""

  def __init__(self, params, scene_ids, kinds=(PubSub.DATA_SCENE,)):
    self.params = params
    self.scene_ids = list(scene_ids)
    self.kinds = tuple(kinds)
    self._lock = threading.Lock()
    self._samples = []
    self._client = None

  def _topics(self):
    for scene_id in self.scene_ids:
      for kind in self.kinds:
        if kind in (PubSub.DATA_SCENE, PubSub.DATA_EXTERNAL):
          yield PubSub.formatTopic(kind, scene_id=scene_id, thing_type="+")
        elif kind == PubSub.EVENT:
          yield PubSub.formatTopic(kind, region_type="+", event_type="+",
                                   scene_id=scene_id, region_id="+")
        else:
          yield PubSub.formatTopic(kind, scene_id=scene_id)

  def _on_message(self, mqttc, obj, msg):
    received = time.monotonic()
    topic = PubSub.parseTopic(msg.topic)
    try:
      data = json.loads(msg.payload.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
      return
    if topic is None or not isinstance(data, dict):
      return
    with self._lock:
      self._samples.append(Sample(received, topic.get("scene_id"), topic["_topic_id"], data, topic))

  def start(self):
    def _subscribe(mqttc):
      for topic in self._topics():
        mqttc.subscribe(topic)
    self._client = mqtt_client(self.params, on_connect=_subscribe, on_message=self._on_message)
    # Subscriptions are acknowledged asynchronously; the first sample proves nothing, so
    # give the broker a moment before callers start publishing.
    time.sleep(0.5)
    return self

  def stop(self):
    if self._client is not None:
      stop_client(self._client)
      self._client = None

  def __enter__(self):
    return self.start()

  def __exit__(self, *exc):
    self.stop()

  def clear(self):
    with self._lock:
      self._samples.clear()

  def samples(self, scene_id, kind=PubSub.DATA_SCENE, since=0.0):
    with self._lock:
      return [s for s in self._samples
              if s.scene_id == scene_id and s.kind == kind and s.received >= since]

  def wait_for(self, predicate, timeout, interval=0.05):
    """Poll *predicate* until it returns a truthy value; return it, or None on timeout."""
    deadline = time.monotonic() + timeout
    while True:
      value = predicate()
      if value:
        return value
      if time.monotonic() >= deadline:
        return None
      time.sleep(interval)


def person_objects(sample, category=CATEGORY):
  """Objects of one category in a scene or regulated payload."""
  return [obj for obj in sample.data.get("objects", [])
          if obj.get("category", obj.get("type")) == category]


def object_ids(samples, category=CATEGORY):
  ids = set()
  for sample in samples:
    ids.update(obj["id"] for obj in person_objects(sample, category))
  return ids


def child_object(oid, x, y, z=0.0, category=CATEGORY, **fields):
  """One wire-level object in the child scene's frame."""
  obj = {"id": oid, "category": category, "translation": [x, y, z]}
  obj.update(fields)
  return obj


class Feed:
  """Publishes one frame per tick on an MQTT topic at a fixed rate.

  *objects_fn* takes the seconds since start and returns the content of that frame, or
  None to stay silent for that tick.
  """

  def __init__(self, params, topic, rate=CHILD_RATE_HZ):
    self.rate = rate
    self._topic = topic
    self._client = mqtt_client(params)
    self._stop = threading.Event()
    self._thread = None
    self.last_published = None

  def _payload(self, content, timestamp):
    raise NotImplementedError

  def close(self):
    self.stop()
    stop_client(self._client)

  def __enter__(self):
    return self

  def __exit__(self, *exc):
    self.close()

  def publish(self, content, timestamp=None):
    self._client.publish(self._topic, json.dumps(self._payload(content, timestamp or get_iso_time())))
    self.last_published = time.monotonic()

  def start(self, objects_fn):
    self.stop()
    self._stop.clear()
    self._thread = threading.Thread(target=self._run, args=(objects_fn,), daemon=True)
    self._thread.start()

  def stop(self):
    self._stop.set()
    if self._thread is not None:
      self._thread.join(timeout=5)
      self._thread = None

  def _run(self, objects_fn):
    start = time.monotonic()
    tick = 0
    while not self._stop.is_set():
      content = objects_fn(time.monotonic() - start)
      if content is not None:
        self.publish(content)
      tick += 1
      delay = start + tick / self.rate - time.monotonic()
      if delay > 0:
        self._stop.wait(delay)

  def run_for(self, seconds, objects_fn):
    self.start(objects_fn)
    time.sleep(seconds)
    self.stop()


class WireChild(Feed):
  """Publishes ``external/{child_uid}/{category}`` frames as a child scene would."""

  def __init__(self, params, child_uid, category=CATEGORY, rate=CHILD_RATE_HZ):
    super().__init__(params, PubSub.formatTopic(
      PubSub.DATA_EXTERNAL, scene_id=child_uid, thing_type=category), rate)
    self.child_uid = child_uid

  def _payload(self, objects, timestamp):
    return {"id": self.child_uid, "timestamp": timestamp, "objects": objects}


class CameraFeed(Feed):
  """Publishes camera detections as pixel boxes, the form both stacks accept."""

  def __init__(self, params, camera_id, rate=CHILD_RATE_HZ):
    super().__init__(params, PubSub.formatTopic(PubSub.DATA_CAMERA, camera_id=camera_id), rate)
    self.camera_id = camera_id

  def _payload(self, detections, timestamp):
    return {"id": self.camera_id, "timestamp": timestamp, "rate": self.rate,
            "objects": {CATEGORY: detections}}


def camera_person(box_px, oid=1):
  return {"id": oid, "category": CATEGORY, "bounding_box_px": dict(box_px)}


def wait_for_link(recorder, child, parent_uid, timeout=LINK_LIVE_TIMEOUT_S,
                  objects_fn=None, is_live=None):
  """Wait until the parent publishes in response to the child's frames.

  By default the child sends empty frames and any parent output proves the link: a live
  link always produces one, and no object is left behind to pollute the scenario that
  follows. A parent that also has camera traffic needs *objects_fn* and *is_live*, a
  predicate on the parent's samples, because its output is not caused by the child alone.
  """
  objects_fn = objects_fn or (lambda _t: [])
  is_live = is_live or bool
  since = time.monotonic()
  child.start(objects_fn)
  seen = recorder.wait_for(lambda: is_live(recorder.samples(parent_uid, since=since)), timeout)
  child.stop()
  assert seen, f"Parent {parent_uid} never reacted to child {child.child_uid} within {timeout}s"
  return seen


class RestSceneFactory:
  """Creates scenes with cameras on one instance and deletes them again.

  The ``scene_factory`` fixture only reaches the default stack; the multi-instance
  profiles need the same service for the parent and for each child instance.
  """

  def __init__(self, params, rest):
    self.params = params
    self.rest = rest
    self._cameras = []
    self._scenes = []

  def __call__(self, name, cameras=(), map_image=None, **fields):
    payload = dict(fields, name=name)
    if map_image:
      path = os.path.join(REPO_ROOT, map_image)
      with open(path, "rb") as handle:
        payload["map"] = (path, handle.read())
    scene = await_database_update(self.params, lambda: self.rest.createScene(payload))
    assert scene, (scene.statusCode, scene.errors)
    self._scenes.append(scene["uid"])
    for camera in cameras:
      created = await_database_update(self.params, lambda camera=camera: self.rest.createCamera({
        "name": camera, "sensor_id": camera, "scene": scene["uid"],
        "transform_type": DEMO_CAMERA_TRANSFORM_TYPE, "transforms": DEMO_CAMERA_TRANSFORMS,
        "resolution": DEMO_CAMERA_RESOLUTION, "intrinsics": DEMO_CAMERA_INTRINSICS}))
      assert created, (created.statusCode, created.errors)
      self._cameras.append(created["uid"])
    return scene

  def close(self):
    for uid in reversed(self._cameras):
      self.rest.deleteCamera(uid)
    for uid in reversed(self._scenes):
      self.rest.deleteScene(uid)


class Hierarchy:
  """Scenes, links, recorders and feeds of one test, all removed when the test ends."""

  def __init__(self, params, rest, scene_factory, prefix):
    self.params = params
    self.rest = rest
    self.prefix = prefix
    self._short = "h" + hashlib.sha1(prefix.encode()).hexdigest()[:6]
    self.links = Links(params, rest)
    self._scene_factory = scene_factory
    self._closers = []

  @classmethod
  def for_instance(cls, params, prefix):
    """A harness for one instance of a multi-instance profile."""
    rest = RESTClient(params["resturl"], rootcert=params["rootcert"])
    assert rest.authenticate(params["user"], params["password"]), \
      f"REST authentication failed for {params['resturl']}"
    factory = RestSceneFactory(params, rest)
    harness = cls(params, rest, factory, prefix)
    harness._closers.append(factory.close)
    return harness

  def camera_id(self, role="cam"):
    """A camera ID unique to this test. Manager limits camera IDs to 20 characters."""
    return f"{self._short}-{role}"

  def scene(self, role, cameras=(), **fields):
    """Create a scene named after the test and role. Returns its UID."""
    fields.setdefault("scale", DEMO_SCENE_SCALE)
    return self._scene_factory(f"{self.prefix}-{role}", cameras=cameras,
                               map_image=DEMO_SCENE_MAP, **fields)["uid"]

  def region(self, scene_uid, name, points):
    """Create a region of interest and wait until the services were told. Returns its UID."""
    result = await_database_update(self.params, lambda: self.rest.createRegion(
      {"scene": scene_uid, "name": name, "points": points}))
    assert result.statusCode == 201, (result.statusCode, result.errors)
    return result["uid"]

  def recorder(self, scene_ids, kinds=(PubSub.DATA_SCENE,)):
    recorder = Recorder(self.params, scene_ids, kinds).start()
    self._closers.append(recorder.stop)
    return recorder

  def child(self, uid):
    feed = WireChild(self.params, uid)
    self._closers.append(feed.close)
    return feed

  def sensor(self, scene_uid, sensor_id, center, radius):
    """Create an environmental sensor with a circular area. Returns its UID."""
    result = await_database_update(self.params, lambda: self.rest.createSensor({
      "scene": scene_uid, "name": sensor_id, "sensor_id": sensor_id, "area": "circle",
      "radius": radius, "center": center, "singleton_type": "environmental"}))
    assert result.statusCode == 201, (result.statusCode, result.errors)
    return result["uid"]

  def set_scene(self, scene_uid, fields):
    """Change scene settings and wait until the services were told."""
    result = await_database_update(self.params, lambda: self.rest.updateScene(scene_uid, fields))
    assert result.statusCode == 200, (result.statusCode, result.errors)

  def camera(self, camera_id, rate=CHILD_RATE_HZ):
    feed = CameraFeed(self.params, camera_id, rate)
    self._closers.append(feed.close)
    return feed

  def close(self):
    for closer in reversed(self._closers):
      try:
        closer()
      except Exception as exc:
        log.warning("Cleanup failed: %s", exc)


class Links:
  """Create, change and remove hierarchy links through the REST API."""

  def __init__(self, params, rest):
    self.params = params
    self.rest = rest

  def link(self, child_uid, parent_uid, transform=None, retrack=True):
    """Link a scene under a parent. Returns the link UID."""
    payload = {"parent": parent_uid}
    if transform is not None:
      payload["transform"] = transform
    result = await_database_update(
      self.params, lambda: self.rest.updateScene(child_uid, payload))
    assert result, (result.statusCode, result.errors)
    link_uid = self.link_uid(parent_uid, child_uid)
    if not retrack:
      self.set_retrack(link_uid, False)
    return link_uid

  def link_remote(self, parent_uid, remote_child_uid, name, host_name, mqtt_user, mqtt_password,
                  translation=(0.0, 0.0, 0.0), rotation=(0.0, 0.0, 0.0), retrack=True):
    """Link a scene of another instance under a parent. Returns the link UID."""
    result = await_database_update(self.params, lambda: self.rest.createChildScene({
      "child_type": "remote", "parent": parent_uid, "remote_child_id": remote_child_uid,
      "child_name": name, "host_name": host_name, "mqtt_username": mqtt_user,
      "mqtt_password": mqtt_password, "retrack": retrack, "transform_type": "euler",
      **{f"transform{i + 1}": float(v) for i, v in enumerate([*translation, *rotation, 1, 1, 1])}}))
    assert result.statusCode == 201, (result.statusCode, result.errors)
    return result["uid"]

  def link_uid(self, parent_uid, child_uid):
    links = self.rest.getChildScene({"parent": parent_uid})
    assert links.statusCode == 200, links.errors
    for link in links["results"]:
      if link.get("child") == child_uid or link.get("name") == self._name(child_uid):
        return link["uid"]
    raise AssertionError(f"No link from {child_uid} to {parent_uid}")

  def _name(self, scene_uid):
    return self.rest.getScene(scene_uid)["name"]

  def update(self, link_uid, fields):
    result = await_database_update(
      self.params, lambda: self.rest.updateChildScene(link_uid, fields))
    assert result.statusCode == 200, (result.statusCode, result.errors)
    return result

  def set_retrack(self, link_uid, retrack):
    return self.update(link_uid, {"retrack": retrack})

  def set_transform(self, link_uid, transform_type, values):
    """Set the link transform as raw ``transform1..N`` values of the given type."""
    fields = {"transform_type": transform_type}
    fields.update({f"transform{i + 1}": float(v) for i, v in enumerate(values)})
    return self.update(link_uid, fields)

  def unlink(self, link_uid):
    result = await_database_update(
      self.params, lambda: self.rest.deleteChildSceneLink(link_uid))
    assert result.statusCode in (200, 204), (result.statusCode, result.errors)


# --- independent expected-value maths: deliberately not scene_common.transform ----------

def _rot_x(a):
  c, s = math.cos(a), math.sin(a)
  return np.array([[1, 0, 0], [0, c, -s], [0, s, c]])


def _rot_y(a):
  c, s = math.cos(a), math.sin(a)
  return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])


def _rot_z(a):
  c, s = math.cos(a), math.sin(a)
  return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])


def quaternion_to_matrix(q):
  x, y, z, w = np.asarray(q, dtype=float) / np.linalg.norm(q)
  return np.array([
    [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
    [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
    [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
  ])


def matrix_to_quaternion(m):
  """Rotation matrix to (x, y, z, w) with w >= 0."""
  trace = m[0, 0] + m[1, 1] + m[2, 2]
  if trace > 0:
    s = 2 * math.sqrt(trace + 1.0)
    q = [(m[2, 1] - m[1, 2]) / s, (m[0, 2] - m[2, 0]) / s, (m[1, 0] - m[0, 1]) / s, s / 4]
  elif m[0, 0] > m[1, 1] and m[0, 0] > m[2, 2]:
    s = 2 * math.sqrt(1.0 + m[0, 0] - m[1, 1] - m[2, 2])
    q = [s / 4, (m[0, 1] + m[1, 0]) / s, (m[0, 2] + m[2, 0]) / s, (m[2, 1] - m[1, 2]) / s]
  elif m[1, 1] > m[2, 2]:
    s = 2 * math.sqrt(1.0 + m[1, 1] - m[0, 0] - m[2, 2])
    q = [(m[0, 1] + m[1, 0]) / s, s / 4, (m[1, 2] + m[2, 1]) / s, (m[0, 2] - m[2, 0]) / s]
  else:
    s = 2 * math.sqrt(1.0 + m[2, 2] - m[0, 0] - m[1, 1])
    q = [(m[0, 2] + m[2, 0]) / s, (m[1, 2] + m[2, 1]) / s, s / 4, (m[1, 0] - m[0, 1]) / s]
  q = np.array(q)
  return q if q[3] >= 0 else -q


def euler_to_matrix(degrees):
  """Intrinsic X-Y-Z rotation, the order the link transform uses."""
  ax, ay, az = (math.radians(a) for a in degrees)
  return _rot_x(ax) @ _rot_y(ay) @ _rot_z(az)


def pose_matrix(translation, rotation, scale):
  """4x4 child-to-parent matrix: translate, then rotate, then scale."""
  matrix = np.eye(4)
  matrix[:3, :3] = rotation @ np.diag(scale)
  matrix[:3, 3] = translation
  return matrix


def apply_pose(matrix, point):
  return (matrix @ np.append(np.asarray(point, dtype=float), 1.0))[:3]


def compose_rotation(link_rotation, child_quaternion):
  """Orientation of a child object in the parent frame, as (x, y, z, w) with w >= 0."""
  return matrix_to_quaternion(link_rotation @ quaternion_to_matrix(child_quaternion))


def same_rotation(actual, expected, tolerance=1e-3):
  """Quaternions describe the same rotation when equal up to sign."""
  a, e = np.asarray(actual, dtype=float), np.asarray(expected, dtype=float)
  return min(np.linalg.norm(a - e), np.linalg.norm(a + e)) <= tolerance


class ChildStatus:
  """Watches ``SYS_CHILDSCENE_STATUS`` of a remote child on the parent's broker."""

  def __init__(self, params, child_uid):
    self._topic = PubSub.formatTopic(PubSub.SYS_CHILDSCENE_STATUS, scene_id=child_uid)
    self._lock = threading.Lock()
    self._seen = []
    self._client = mqtt_client(
      params, on_connect=lambda mqttc: mqttc.subscribe(self._topic), on_message=self._on_message)

  def _on_message(self, mqttc, obj, msg):
    text = msg.payload.decode("utf-8", errors="replace")
    if text != "isConnected":
      with self._lock:
        self._seen.append(text)

  def close(self):
    stop_client(self._client)

  def seen(self):
    with self._lock:
      return list(self._seen)

  def wait_for(self, status, timeout):
    """Ask the parent for the status until it reports *status*."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
      self._client.publish(self._topic, "isConnected")
      time.sleep(1.0)
      if self.seen() and self.seen()[-1] == status:
        return True
    return False
