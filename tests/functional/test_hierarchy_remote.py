#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""H-07: a remote child, one that lives on another instance behind its own broker."""

import time

import numpy as np
import pytest

from scene_common.mqtt import PubSub
from tests.functional.common_hierarchy import (
  ChildStatus, Hierarchy, camera_person, child_object, mqtt_client, object_ids, person_objects,
  stop_client)
from tests.functional.common_remote_child import load_controller_mqtt_creds
from tests.utils.camera_boxes import normalized_to_pixel_box
from tests.utils.profiles import HIER_CONTROLLER
from tests.utils.spec import AUTH_CONTROLLER, FuncTestSpec

SCENESCAPE_SPEC = FuncTestSpec(profile=HIER_CONTROLLER, auth=AUTH_CONTROLLER)

PERSON_BOX_PX = normalized_to_pixel_box({"x": 0.56, "y": 0.0, "width": 0.24, "height": 0.49})
EVERYWHERE = [(-50.0, -50.0), (50.0, -50.0), (50.0, 50.0), (-50.0, 50.0)]
SHIFT = (10.0, 0.0, 0.0)
CHILD_OBJECT = "h07-object"
CHILD_POSITION = (1.0, 2.0, 0.0)
STATUS_TIMEOUT_S = 60
CATALOG_TIMEOUT_S = 30
DATA_TIMEOUT_S = 60
EVENT_TIMEOUT_S = 60
UNCONNECTED_WINDOW_S = 20
UNREACHABLE_BROKER = "unreachable-broker.scenescape.intel.com"
CATALOG_REPUBLISHES = 3


@pytest.fixture
def instances(hierarchy_env):
  parent = Hierarchy.for_instance(hierarchy_env["parent"], "h07p")
  child = Hierarchy.for_instance(hierarchy_env["child1"], "h07c")
  yield parent, child
  child.close()
  parent.close()


def cached_catalog(parent_h, parent, field):
  links = parent_h.rest.getChildScene({"parent": parent})
  assert links.statusCode == 200, links.errors
  return {entry.get("uuid") for entry in links["results"][0].get(field, [])}


@pytest.mark.test_name("NEX-T99007")
def test_remote_child(hierarchy_env, instances):
  """Status, objects, events and catalogs cross brokers; an unreachable child and restarts are handled."""
  parent_h, child_h = instances
  env = hierarchy_env
  user, password = load_controller_mqtt_creds(env["parent"]["auth"])
  child_broker = env["child1"]["docker_broker_host"]

  parent_camera = parent_h.camera_id()
  child_camera = child_h.camera_id()
  parent = parent_h.scene("parent", cameras=[parent_camera])
  child = child_h.scene("child", cameras=[child_camera])
  bad_child = child_h.scene("bad")
  roi = child_h.region(child, "h07-roi", EVERYWHERE)
  sensor = child_h.sensor(child, "h07-sensor", (4.5, 3.2), 50.0)
  child_name = f"{child_h.prefix}-child"

  recorder = parent_h.recorder([parent], (PubSub.DATA_SCENE, PubSub.EVENT))
  parent_h.links.link_remote(parent, child, child_name, child_broker, user, password,
                             translation=SHIFT, retrack=False)

  status = ChildStatus(env["parent"], child)
  try:
    assert status.wait_for("connected", STATUS_TIMEOUT_S), \
      f"The remote child never reported connected: {status.seen()}"

    # Objects arrive transformed and keep their ID.
    feed = child_h.child(child)
    feed.start(lambda _t: [child_object(CHILD_OBJECT, *CHILD_POSITION)])
    expected = np.array(CHILD_POSITION) + np.array(SHIFT)

    def shown():
      return any(o["id"] == CHILD_OBJECT
                 and np.linalg.norm(np.array(o["translation"]) - expected) <= 0.001
                 for s in recorder.samples(parent) for o in person_objects(s))
    assert recorder.wait_for(shown, DATA_TIMEOUT_S), "The remote child's object never arrived"

    # The cached region catalog equals the child's.
    assert recorder.wait_for(lambda: cached_catalog(parent_h, parent, "cached_rois") == {roi},
                             CATALOG_TIMEOUT_S), "The cached ROI catalog never matched the child's"
    assert recorder.wait_for(
      lambda: cached_catalog(parent_h, parent, "cached_sensors") == {sensor},
      CATALOG_TIMEOUT_S), "The cached sensor catalog never matched the child's"

    # A child that republishes an unchanged catalog does not disturb the parent's own tracks.
    parent_h.camera(parent_camera).start(lambda _t: [camera_person(PERSON_BOX_PX)])
    own = lambda: object_ids(recorder.samples(parent)[-20:]) - {CHILD_OBJECT}
    assert recorder.wait_for(lambda: len(own()) == 1, DATA_TIMEOUT_S)
    own_id = own()
    republisher = mqtt_client(env["child1"])
    try:
      since = time.monotonic()
      for _ in range(CATALOG_REPUBLISHES):
        republisher.publish(PubSub.formatTopic(PubSub.CMD_DATABASE), "update", qos=1)
        time.sleep(2.0)
    finally:
      stop_client(republisher)
    after = recorder.samples(parent, since=since)
    assert after, "Parent output stopped while the child republished its catalog"
    assert object_ids(after) - {CHILD_OBJECT} == own_id, "The parent's own track changed identity"

    # A region event raised in the child shows up on the parent, attributed to the child.
    child_h.camera(child_camera).start(
      lambda t: [camera_person(PERSON_BOX_PX)] if int(t / 2) % 2 == 0 else [])
    assert recorder.wait_for(
      lambda: [s for s in recorder.samples(parent, PubSub.EVENT)
               if s.data.get("metadata", {}).get("from_child_scene") == child_name
               and s.topic.get("region_id") == roi],
      EVENT_TIMEOUT_S), "The child's region event never arrived on the parent"

    # A child whose broker cannot be reached never connects, and nothing from that child
    # arrives. The test broker accepts any credentials (allow_anonymous), so wrong credentials
    # cannot be used for this.
    parent_h.links.link_remote(parent, bad_child, f"{child_h.prefix}-bad", UNREACHABLE_BROKER,
                               user, password, retrack=False)
    bad_status = ChildStatus(env["parent"], bad_child)
    try:
      assert not bad_status.wait_for("connected", UNCONNECTED_WINDOW_S)
    finally:
      bad_status.close()
    child_h.child(bad_child).run_for(5.0, lambda _t: [child_object("h07-bad-object", 3.0, 3.0)])
    assert "h07-bad-object" not in object_ids(recorder.samples(parent))

    # Losing and regaining the child's broker is reported.
    env["env"].docker.compose.stop(["child1-broker"])
    assert status.wait_for("disconnected", STATUS_TIMEOUT_S), \
      f"A stopped child broker was not reported: {status.seen()}"
    env["env"].docker.compose.start(["child1-broker"])
    assert status.wait_for("connected", STATUS_TIMEOUT_S * 2), \
      f"The child never reconnected: {status.seen()}"
  finally:
    status.close()
