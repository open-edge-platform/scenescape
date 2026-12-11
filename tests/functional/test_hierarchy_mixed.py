#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""H-14: a hierarchy over the wire between two instances.

Only the wire contract is used: topics, payloads and the link's REST fields. That makes this
test valid for any pairing of Scene Controller and Tracker; the profile decides who plays
parent and who plays child.
"""

import time

import numpy as np
import pytest

from scene_common.mqtt import PubSub
from tests.functional.common_hierarchy import (
  ChildStatus, Hierarchy, apply_pose, camera_person, child_object, euler_to_matrix, person_objects,
  pose_matrix)
from tests.functional.common_remote_child import load_controller_mqtt_creds
from tests.utils.camera_boxes import normalized_to_pixel_box
from tests.utils.profiles import HIER_CONTROLLER
from tests.utils.spec import AUTH_CONTROLLER, FuncTestSpec

SCENESCAPE_SPEC = FuncTestSpec(profile=HIER_CONTROLLER, auth=AUTH_CONTROLLER)

PERSON_BOX_PX = normalized_to_pixel_box({"x": 0.56, "y": 0.0, "width": 0.24, "height": 0.49})
EVERYWHERE = [(-50.0, -50.0), (50.0, -50.0), (50.0, 50.0), (-50.0, 50.0)]
TRANSLATION = (10.0, 0.0, 0.0)
ROTATION = (0.0, 0.0, 90.0)
CHILD_OBJECT = "h14-object"
CHILD_POSITION = (1.0, 2.0, 0.0)
TIMEOUT_S = 60
SILENCE_WINDOW_S = 4.0
UNLINK_GRACE_S = 3.0


@pytest.fixture
def instances(hierarchy_env):
  parent = Hierarchy.for_instance(hierarchy_env["parent"], "h14p")
  child = Hierarchy.for_instance(hierarchy_env["child1"], "h14c")
  yield parent, child
  child.close()
  parent.close()


@pytest.mark.test_name("NEX-T99014")
def test_hierarchy_over_the_wire(hierarchy_env, instances):
  """Objects and events propagate with the right transform until the link is removed."""
  parent_h, child_h = instances
  user, password = load_controller_mqtt_creds(hierarchy_env["parent"]["auth"])

  camera_id = child_h.camera_id()
  parent = parent_h.scene("parent")
  child = child_h.scene("child", cameras=[camera_id])
  roi = child_h.region(child, "h14-roi", EVERYWHERE)
  child_name = f"{child_h.prefix}-child"
  recorder = parent_h.recorder([parent], (PubSub.DATA_SCENE, PubSub.EVENT))
  link = parent_h.links.link_remote(
    parent, child, child_name, hierarchy_env["child1"]["docker_broker_host"], user, password,
    translation=TRANSLATION, rotation=ROTATION, retrack=False)

  status = ChildStatus(hierarchy_env["parent"], child)
  try:
    assert status.wait_for("connected", TIMEOUT_S), f"Child never connected: {status.seen()}"

    expected = apply_pose(
      pose_matrix(TRANSLATION, euler_to_matrix(ROTATION), (1.0, 1.0, 1.0)), CHILD_POSITION)
    feed = child_h.child(child)
    feed.start(lambda _t: [child_object(CHILD_OBJECT, *CHILD_POSITION)])
    assert recorder.wait_for(
      lambda: any(o["id"] == CHILD_OBJECT
                  and np.linalg.norm(np.array(o["translation"]) - expected) <= 0.001
                  for s in recorder.samples(parent) for o in person_objects(s)),
      TIMEOUT_S), f"The child's object never arrived at {expected.round(3).tolist()}"

    child_h.camera(camera_id).start(
      lambda t: [camera_person(PERSON_BOX_PX)] if int(t / 2) % 2 == 0 else [])
    assert recorder.wait_for(
      lambda: [s for s in recorder.samples(parent, PubSub.EVENT)
               if s.data.get("metadata", {}).get("from_child_scene") == child_name
               and s.topic.get("region_id") == roi],
      TIMEOUT_S), "The child's region event never arrived"

    parent_h.links.unlink(link)
    time.sleep(UNLINK_GRACE_S)
    start = time.monotonic()
    time.sleep(SILENCE_WINDOW_S)
    assert not any(person_objects(s) for s in recorder.samples(parent, since=start)), \
      "Objects kept arriving after the link was removed"
    assert not [s for s in recorder.samples(parent, PubSub.EVENT, since=start)
                if s.data.get("metadata", {}).get("from_child_scene") == child_name], \
      "Events kept arriving after the link was removed"
  finally:
    status.close()
