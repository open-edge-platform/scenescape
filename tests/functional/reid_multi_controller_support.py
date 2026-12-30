#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Drive the three-controller ReID stack and check schema-rejection outcomes."""

import base64
import json
import os
import re
import struct
import time
from contextlib import contextmanager

import numpy as np

from scene_common.mqtt import PubSub
from scene_common.reid_constants import SCHEMA_NAME
from scene_common.rest_client import RESTClient
from scene_common.timestamp import get_iso_time

from tests.functional.reid_backend import wait_for_reid_backend_ready
from tests.functional.reid_scene_collector import SceneIdentityCollector
from tests.functional.reid_vdms_state import (
  assert_snapshots_equal,
  snapshot_vdms_state,
  vdms_client,
)
from tests.utils.log import get_logger
from tests.utils.profiles import REID_MULTI_CONTROLLER

log = get_logger(__name__)

CONTROLLERS = ("scene", "scene-b", "scene-c")
REID_DIMENSIONS = 256
REID_MODEL = "person-reidentification-retail-0287"
PERSON_BBOX = {"x": 100, "y": 100, "width": 120, "height": 240}
SCHEMA_ATTEMPT_TIMEOUT_S = 30

# Any of these in a controller log means a timeout could be a connectivity failure.
VDMS_CONNECTION_ERRORS = (
  "Failed to connect to VDMS",
  "Cannot send query to VDMS",
  "VDMS reconnect failed",
  "Failed to receive a complete VDMS query response",
)
SCHEMA_READY_LOG = re.compile(r"ensureSchema: (Created|Verified existing) VDMS descriptor set")


def make_embedding(seed=0):
  """Return a deterministic unit-norm 256-float embedding."""
  vec = np.random.default_rng(seed).standard_normal(REID_DIMENSIONS)
  return (vec / np.linalg.norm(vec)).astype(np.float32)


def person_frame(camera_id, embedding):
  """Camera-frame payload with one person carrying a ReID embedding."""
  packed = struct.pack(f"{REID_DIMENSIONS}f", *embedding)
  return {
    "id": camera_id,
    "timestamp": get_iso_time(),
    "rate": 10.0,
    "objects": {"person": [{
      "id": 1,
      "category": "person",
      "bounding_box_px": PERSON_BBOX,
      "metadata": {"reid": {
        "embedding_vector": base64.b64encode(packed).decode("utf-8"),
        "model_name": REID_MODEL,
      }},
    }]},
  }


@contextmanager
def mqtt_client(params):
  """Yield a connected, looping PubSub client."""
  pubsub = PubSub(
    params["auth"], None, params["rootcert"], params["broker_url"],
    port=int(params["broker_port"]), keepalive=60)
  pubsub.connect()
  pubsub.loopStart()
  try:
    for _ in range(100):
      if pubsub.isConnected():
        break
      time.sleep(0.1)
    assert pubsub.isConnected(), "Failed to connect to MQTT broker"
    yield pubsub
  finally:
    pubsub.loopStop()
    pubsub.disconnect()


def get_scene_and_camera(params):
  """Return (scene uid, camera id) of the first scene that has a camera."""
  rest = RESTClient(params["resturl"], rootcert=params["rootcert"])
  assert rest.authenticate(params["user"], params["password"]), "Auth failed"
  scenes = rest.getScenes({}).get("results", [])
  for scene in scenes:
    cameras = rest.getCameras({"scene": scene["uid"]}).get("results", [])
    if cameras:
      return scene["uid"], cameras[0]["uid"]
  raise AssertionError("No scene with a configured camera found")


def get_camera_id(params):
  """Return the id of the first camera of the first scene that has one."""
  return get_scene_and_camera(params)[1]


def publish_embedding_frames(pubsub, camera_id, embedding, frames=5, interval=0.1):
  """Publish *frames* copies of one embedded person detection."""
  topic = PubSub.formatTopic(PubSub.DATA_CAMERA, camera_id=camera_id)
  for _ in range(frames):
    pubsub.publish(topic, json.dumps(person_frame(camera_id, embedding)))
    time.sleep(interval)


def controller_logs(env, service):
  return env.docker.compose.logs(services=[service], no_log_prefix=True)


def wait_for_controller_logs(env, publish, pattern, min_count,
                             timeout=SCHEMA_ATTEMPT_TIMEOUT_S):
  """Call *publish* repeatedly until every controller logged *pattern* min_count times.

  @return  Service name -> match count.
  @raise   AssertionError naming each controller short of min_count when *timeout* elapses.
  """
  regex = re.compile(pattern)
  deadline = time.monotonic() + timeout
  while True:
    publish()
    counts = {s: len(regex.findall(controller_logs(env, s))) for s in CONTROLLERS}
    if all(n >= min_count for n in counts.values()):
      return counts
    if time.monotonic() >= deadline:
      short = [s for s, n in counts.items() if n < min_count]
      tails = "\n".join(
        f"--- {s} ---\n" + "\n".join(controller_logs(env, s).splitlines()[-15:])
        for s in short)
      raise AssertionError(
        f"controllers {short} logged fewer than {min_count} match(es) of /{pattern}/ "
        f"within {timeout}s (counts: {counts})\n{tails}")


def assert_no_ready_or_connection_errors(env):
  """No controller reported schema ready or hit a VDMS connection failure."""
  for service in CONTROLLERS:
    text = controller_logs(env, service)
    ready = SCHEMA_READY_LOG.search(text)
    assert not ready, f"{service} reported schema ready: {ready.group(0)}"
    for error in VDMS_CONNECTION_ERRORS:
      assert error not in text, f"{service} logged a VDMS connection error: {error}"


def assert_schema_rejected(env, params, set_name, diagnostic):
  """Check every controller rejects the seeded schema and leaves VDMS untouched.

  @param diagnostic  Text that follows "ensureSchema: '<set_name>' " in the
                     controller's rejection message.
  """
  failure = re.escape(
    f"ReID schema initialization failed: ensureSchema: '{set_name}' {diagnostic}")

  with vdms_client(set_name=set_name) as db:
    seeded = snapshot_vdms_state(db, set_name)

  with mqtt_client(params) as pubsub:
    camera_id = get_camera_id(params)
    embedding = make_embedding()
    publish = lambda: publish_embedding_frames(pubsub, camera_id, embedding)
    wait_for_controller_logs(env, publish, failure, min_count=1)
    assert_no_ready_or_connection_errors(env)
    wait_for_controller_logs(env, publish, failure, min_count=2)

  time.sleep(1)  # let in-flight handlers finish before the final snapshot
  assert_no_ready_or_connection_errors(env)
  with vdms_client(set_name=set_name) as db:
    assert_snapshots_equal(seeded, snapshot_vdms_state(db, set_name))


# --- Concurrent schema initialization race ---------------------------------

# Host directory shared with the controllers' hook; see compose.scene-reid-schema-race.yml.
RACE_HOST_DIR_ENV = "REID_SCHEMA_RACE_HOST_DIR"
RACE_ITERATION_CAP_S = 180
RACE_BARRIER_A_TIMEOUT_S = 30
RACE_BARRIER_B_TIMEOUT_S = 10
RACE_START_SKEW_S = 0.05
SCHEMA_READY_TIMEOUT_S = 15
EXPECTED_SCHEMA = (REID_DIMENSIONS, "IP")
# Any of these means a schema RuntimeError was raised, even if connect() swallowed it.
SCHEMA_ERROR_LOG = re.compile(
  r"ReID schema initialization failed|Failed to initialize VDMS schema|RuntimeError")


@contextmanager
def compose_env(key, value):
  """Set (or with None, remove) a process env var for Compose, restoring it on exit."""
  previous = os.environ.get(key)
  if value is None:
    os.environ.pop(key, None)
  else:
    os.environ[key] = value
  try:
    yield
  finally:
    if previous is None:
      os.environ.pop(key, None)
    else:
      os.environ[key] = previous


def wait_for_controllers_subscribed(env):
  """Wait until every controller's fresh log shows its readiness line."""
  config = REID_MULTI_CONTROLLER.wait_for["scene"]
  pattern = re.compile(config.log_pattern)
  deadline = time.monotonic() + config.timeout
  while True:
    pending = [s for s in CONTROLLERS if not pattern.search(controller_logs(env, s))]
    if not pending:
      return
    if time.monotonic() >= deadline:
      raise AssertionError(
        f"controllers {pending} did not log /{config.log_pattern}/ within {config.timeout}s")
    time.sleep(1)


def reset_reid_stack(env):
  """Recreate vdms with an empty database, then the controllers against it.

  Removing the containers together with their anonymous volumes means no
  controller writes to the old VDMS and no process-local schema state survives.
  """
  compose = env.docker.compose
  compose.rm(services=[*CONTROLLERS, "vdms"], stop=True, volumes=True)
  compose.up(services=["vdms"], detach=True, dependencies=False, build=False, quiet=True)
  assert wait_for_reid_backend_ready(), "VDMS did not accept host connections after reset"
  compose.up(services=list(CONTROLLERS), detach=True, dependencies=False,
             build=False, quiet=True)
  wait_for_controllers_subscribed(env)


def read_race_timelines(race_dir):
  """Controller name -> timeline the hook wrote so far."""
  timelines = {}
  for path in race_dir.glob("*.json"):
    try:
      timelines[path.stem] = json.loads(path.read_text())
    except ValueError:
      continue  # caught mid-write
  return timelines


def _budget(deadline, cap):
  remaining = deadline - time.monotonic()
  assert remaining > 0, f"iteration exceeded its {RACE_ITERATION_CAP_S}s cap"
  return min(cap, remaining)


def _wait_for_timeline_key(race_dir, publish, key, timeout, description):
  """Republish until every controller's timeline has *key*; name those that never do."""
  deadline = time.monotonic() + timeout
  while True:
    publish()
    timelines = read_race_timelines(race_dir)
    missing = [s for s in CONTROLLERS if key not in timelines.get(s, {})]
    if not missing:
      return timelines
    if time.monotonic() >= deadline:
      raise AssertionError(
        f"controllers {missing} missed {description} within {timeout:.0f}s "
        f"(timelines: {timelines})")


def _assert_race_outcome(timelines):
  not_released = [s for s in CONTROLLERS
                  if not (timelines[s]["barrier_a_released"] and timelines[s]["barrier_b_released"])]
  assert not not_released, f"barrier timed out on {not_released}: {timelines}"

  starts = {s: timelines[s]["started"] for s in CONTROLLERS}
  skew = max(starts.values()) - min(starts.values())
  assert skew <= RACE_START_SKEW_S, \
    f"create calls started {skew * 1000:.1f} ms apart (max {RACE_START_SKEW_S * 1000:.0f} ms): {starts}"

  outcomes = {s: timelines[s]["outcome"] for s in CONTROLLERS}
  creators = [s for s, o in outcomes.items() if o == "created"]
  assert len(creators) == 1, f"expected exactly one controller to create the set: {outcomes}"
  unexpected = {s: o for s, o in outcomes.items() if o not in ("created", "already exists")}
  assert not unexpected, f"create call failed: {unexpected}"


def _assert_no_schema_errors(env):
  for service in CONTROLLERS:
    found = SCHEMA_ERROR_LOG.search(controller_logs(env, service))
    assert not found, f"{service} raised or logged a schema error: {found.group(0)}"


def _assert_marker_agrees(set_name):
  with vdms_client(set_name=set_name) as db:
    markers = [m for m in snapshot_vdms_state(db, set_name)["markers"]
               if m.get("set_name") == set_name]
  assert markers, f"no ReidSchemaMarker row for '{set_name}'"
  pairs = {(m.get("dimensions"), m.get("metric")) for m in markers}
  assert pairs == {EXPECTED_SCHEMA}, f"marker rows disagree: {pairs} (rows: {markers})"


def run_schema_race_iteration(env, params, race_dir, deadline):
  """Reset the stack, force the three first create calls to overlap, and check the outcome."""
  for stale in race_dir.glob("*.json"):
    stale.unlink()
  reset_reid_stack(env)

  scene_uid, camera_id = get_scene_and_camera(params)
  embedding = make_embedding()
  with mqtt_client(params) as pubsub, SceneIdentityCollector(pubsub, scene_uid) as scenes:
    publish = lambda: publish_embedding_frames(pubsub, camera_id, embedding)

    # Delivery order is not controlled, so keep publishing until all three arrived.
    _wait_for_timeline_key(
      race_dir, publish, "arrived",
      _budget(deadline, RACE_BARRIER_A_TIMEOUT_S), "Barrier A")
    timelines = _wait_for_timeline_key(
      race_dir, publish, "barrier_b_released",
      _budget(deadline, RACE_BARRIER_B_TIMEOUT_S + 5), "Barrier B")
    _assert_race_outcome(timelines)

    wait_for_controller_logs(
      env, publish, SCHEMA_READY_LOG.pattern, min_count=1,
      timeout=_budget(deadline, SCHEMA_READY_TIMEOUT_S))
    log.info("Scene messages observed during race: %d", scenes.message_count())

  _assert_no_schema_errors(env)
  _assert_marker_agrees(SCHEMA_NAME)
  _budget(deadline, 0)


def save_race_artifacts(env, race_dir):
  """Write each controller's log next to the timelines the hook already left in *race_dir*."""
  for service in CONTROLLERS:
    try:
      (race_dir / f"{service}.log").write_text(controller_logs(env, service))
    except Exception as err:
      log.warning("Could not save %s log: %s", service, err)


def run_schema_race(env, params, race_dir, iterations):
  """Run *iterations* races, stopping at the first failure without retrying."""
  for iteration in range(1, iterations + 1):
    log.info("Schema race iteration %d/%d", iteration, iterations)
    deadline = time.monotonic() + RACE_ITERATION_CAP_S
    try:
      run_schema_race_iteration(env, params, race_dir, deadline)
    except Exception:
      save_race_artifacts(env, race_dir)
      log.error("Schema race iteration %d/%d failed; logs and timelines are in %s",
                iteration, iterations, race_dir)
      raise
