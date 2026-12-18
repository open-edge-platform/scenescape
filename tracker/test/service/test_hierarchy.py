#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""
Scene hierarchy service tests for tracker.

A camera-less parent scene is linked to two child scenes through the mock Manager
(`GET /api/v1/scenes/child`). The tests publish child tracks on
`scenescape/external/{child}/thing` and observe the parent's output on
`scenescape/data/scene/{parent}/thing`:
- retrack=false keeps the child's track ID, retrack=true assigns a parent ID
- tracks are moved into the parent frame with the link pose
- held tracks expire after the child goes silent
- unlinked publishers and invalid messages (lag, schema, category) are dropped
- a link change followed by a database update restarts the tracker and binds the new link
"""

import json
import re
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import paho.mqtt.client as mqtt
import pytest
from waiting import wait, TimeoutExpired

from utils.docker import (
    get_broker_host,
    get_container_logs,
    is_tracker_ready,
    wait_for_readiness,
    DEFAULT_TIMEOUT,
    POLL_INTERVAL,
)
from utils.schema import validate_scene_output

PARENT = "aaaaaaaa-0000-4000-8000-000000000001"
CHILD_KEEP = "aaaaaaaa-0000-4000-8000-000000000002"  # retrack=false, translation [10, 0, 0], yaw 90
CHILD_RETRACK = "aaaaaaaa-0000-4000-8000-000000000003"  # retrack=true, identity pose, remote
SECRET = "never-log-this-broker-password"

TOPIC_PARENT_OUTPUT = f"scenescape/data/scene/{PARENT}/thing"
TOPIC_DATABASE_UPDATE = "scenescape/cmd/database"
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


def now_iso(offset_s=0.0):
  moment = datetime.now(timezone.utc) + timedelta(seconds=offset_s)
  return moment.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def child_object(object_id, translation=(1.0, 0.0, 0.0), velocity=(1.0, 0.0, 0.0)):
  return {
      "id": object_id,
      "category": "thing",
      "translation": list(translation),
      "velocity": list(velocity),
      "angular_velocity": [0.0, 0.0, 0.0],
      "size": [0.5, 0.5, 1.8],
      "rotation": [0.0, 0.0, 0.0, 1.0],
  }


def child_message(child_id, objects, timestamp=None):
  return {"id": child_id, "name": f"child {child_id[-1]}", "timestamp": timestamp or now_iso(),
          "objects": objects}


class ParentOutput:
  """Collects the parent's output messages."""

  def __init__(self, docker):
    self.messages = []
    self._lock = threading.Lock()
    host, port = get_broker_host(docker)
    self.client = mqtt.Client(
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"test-hier-{uuid.uuid4().hex[:8]}")
    self.client.on_message = self._on_message
    self.client.connect(host, port, keepalive=60)
    self.client.loop_start()
    self.client.subscribe(TOPIC_PARENT_OUTPUT, qos=1)

  def _on_message(self, client, userdata, msg):
    message = json.loads(msg.payload.decode())
    validate_scene_output(message)
    with self._lock:
      self.messages.append(message)

  def publish(self, topic, payload):
    self.client.publish(topic, payload if isinstance(payload, str) else json.dumps(payload),
                        qos=1).wait_for_publish()

  def publish_child(self, child_id, objects, timestamp=None, category="thing"):
    self.publish(f"scenescape/external/{child_id}/{category}",
                 child_message(child_id, objects, timestamp))

  def snapshot(self):
    with self._lock:
      return list(self.messages)

  def objects_with_id(self, object_id):
    return [o for m in self.snapshot() for o in m["objects"] if o["id"] == object_id]

  def wait_for(self, predicate, timeout=DEFAULT_TIMEOUT):
    wait(lambda: predicate(self.snapshot()), timeout_seconds=timeout, sleep_seconds=POLL_INTERVAL)

  def close(self):
    self.client.loop_stop()
    self.client.disconnect()


@pytest.fixture
def parent_output(tracker_service_hierarchy):
  output = ParentOutput(tracker_service_hierarchy["docker"])
  yield output
  output.close()


def send_until_seen(output, child_id, object_id, **kwargs):
  """Publish a child track repeatedly until it shows up in the parent output."""
  def seen(_):
    output.publish_child(child_id, [child_object(object_id, **kwargs)])
    time.sleep(0.1)
    return bool(output.objects_with_id(object_id))
  wait(lambda: seen(None), timeout_seconds=DEFAULT_TIMEOUT, sleep_seconds=POLL_INTERVAL)


def send_until_any_object(output, child_id, object_id):
  """Publish a child track repeatedly until the parent publishes any object (IDs are rewritten)."""
  def seen():
    output.publish_child(child_id, [child_object(object_id)])
    time.sleep(0.1)
    return any(m["objects"] for m in output.snapshot())
  wait(seen, timeout_seconds=DEFAULT_TIMEOUT, sleep_seconds=POLL_INTERVAL)


def test_camera_less_parent_loads_links_and_keeps_credentials_out_of_logs(
        tracker_service_hierarchy):
  docker = tracker_service_hierarchy["docker"]

  assert is_tracker_ready(docker), "Tracker should be ready for a parent without cameras"
  logs = get_container_logs(docker, "tracker")
  assert "Loaded 1 scenes from Manager API" in logs, logs[-500:]
  assert "Fetched scenes/child from Manager API" in logs, logs[-500:]
  for child in (CHILD_KEEP, CHILD_RETRACK):
    assert f"scenescape/external/{child}/+" in logs, f"No subscription for {child}"
  assert SECRET not in logs
  assert "mqtt_password" not in logs


def test_retrack_false_child_track_keeps_id_at_transformed_position(parent_output):
  send_until_seen(parent_output, CHILD_KEEP, "keep-me-1",
                  translation=(1.0, 0.0, 0.0), velocity=(1.0, 0.0, 0.0))

  tracked = parent_output.objects_with_id("keep-me-1")[-1]
  # Link pose: yaw 90 degrees, then translation [10, 0, 0]
  assert tracked["translation"] == pytest.approx([10.0, 1.0, 0.0], abs=1e-6)
  assert tracked["velocity"] == pytest.approx([0.0, 1.0, 0.0], abs=1e-6)
  assert tracked["size"] == pytest.approx([0.5, 0.5, 1.8])


def test_retrack_true_child_track_gets_a_parent_id_that_stays_stable(parent_output):
  send_until_any_object(parent_output, CHILD_RETRACK, "child-owned-id")

  assert not parent_output.objects_with_id("child-owned-id"), "child ID must not reach the parent"
  parent_ids = {o["id"] for m in parent_output.snapshot() for o in m["objects"]}
  assert len(parent_ids) == 1
  assert UUID_RE.match(next(iter(parent_ids)))

  parent_output.publish_child(CHILD_RETRACK, [child_object("child-owned-id")])
  time.sleep(0.3)
  assert {o["id"] for m in parent_output.snapshot() for o in m["objects"]} == parent_ids


def test_held_tracks_expire_after_the_child_goes_silent(parent_output):
  send_until_seen(parent_output, CHILD_KEEP, "expiring-1")
  sent_at = time.monotonic()

  # tracking.max_unreliable_time_s is 1.0 s: the parent keeps publishing the held track, then
  # publishes one empty message.
  parent_output.wait_for(lambda msgs: bool(msgs) and msgs[-1]["objects"] == [], timeout=8)
  assert time.monotonic() - sent_at >= 0.9, "track dropped before the hold time"

  count = len(parent_output.snapshot())
  time.sleep(1.0)
  assert len(parent_output.snapshot()) == count, "parent keeps publishing after the sets expired"


def test_empty_child_message_clears_its_tracks_at_once(parent_output):
  send_until_seen(parent_output, CHILD_KEEP, "cleared-1")

  parent_output.publish_child(CHILD_KEEP, [])

  parent_output.wait_for(lambda msgs: bool(msgs) and msgs[-1]["objects"] == [], timeout=3)


def test_unlinked_publisher_is_ignored(parent_output):
  stranger = "aaaaaaaa-0000-4000-8000-0000000000ff"
  for _ in range(3):
    parent_output.publish_child(stranger, [child_object("stranger-1")])
    time.sleep(0.1)
  # Positive control: the linked child still works
  send_until_seen(parent_output, CHILD_KEEP, "control-1")

  assert not parent_output.objects_with_id("stranger-1")


@pytest.mark.parametrize("case", ["lag", "schema", "category"])
def test_invalid_child_message_is_dropped_and_valid_one_passes(parent_output,
                                                               tracker_service_hierarchy, case):
  docker = tracker_service_hierarchy["docker"]
  bad_id = f"bad-{case}"

  if case == "lag":
    parent_output.publish_child(CHILD_KEEP, [child_object(bad_id)], timestamp=now_iso(-30))
    expected_log = "Dropping lagged message"
  elif case == "schema":
    # Envelope without the required `objects`
    parent_output.publish(f"scenescape/external/{CHILD_KEEP}/thing",
                          {"id": CHILD_KEEP, "name": bad_id, "timestamp": now_iso()})
    expected_log = "Failed to parse child scene message"
  else:
    parent_output.publish_child(CHILD_KEEP, [child_object(bad_id)], category="bad category")
    expected_log = "Category contains invalid characters"

  wait(lambda: expected_log in get_container_logs(docker, "tracker"),
       timeout_seconds=DEFAULT_TIMEOUT, sleep_seconds=POLL_INTERVAL)
  # Positive control: a valid message goes through
  send_until_seen(parent_output, CHILD_KEEP, "valid-control")

  assert not parent_output.objects_with_id(bad_id)


def set_child_links(docker, rows):
  """Replace the links the mock Manager serves."""
  script = ("import sys, urllib.request; "
            "urllib.request.urlopen(urllib.request.Request("
            "'http://localhost:8000/mock/child-scenes', data=sys.argv[1].encode(), "
            "headers={'Content-Type': 'application/json'}))")
  docker.compose.execute("mock-manager", ["python", "-c", script, json.dumps(rows)], tty=False)


def test_link_change_restarts_tracker_and_binds_the_new_link(parent_output,
                                                             tracker_service_hierarchy):
  docker = tracker_service_hierarchy["docker"]
  new_child = "aaaaaaaa-0000-4000-8000-000000000004"
  startups = get_container_logs(docker, "tracker").count("Tracker service starting")

  # Before the change the new child is not linked
  for _ in range(3):
    parent_output.publish_child(new_child, [child_object("new-link-1")])
    time.sleep(0.1)
  assert not parent_output.objects_with_id("new-link-1")

  set_child_links(docker, {"results": [
      {"child": new_child, "parent": PARENT, "retrack": False,
       "transform": {"translation": [0, 0, 0], "rotation": [0, 0, 0], "scale": [1, 1, 1]}}]})
  parent_output.publish(TOPIC_DATABASE_UPDATE, "update")

  wait(lambda: get_container_logs(docker, "tracker").count("Tracker service starting") > startups,
       timeout_seconds=DEFAULT_TIMEOUT, sleep_seconds=POLL_INTERVAL)
  wait_for_readiness(docker, timeout=30)

  send_until_seen(parent_output, new_child, "new-link-1")
  assert parent_output.objects_with_id("new-link-1")[-1]["translation"] == pytest.approx(
      [1.0, 0.0, 0.0], abs=1e-6)
