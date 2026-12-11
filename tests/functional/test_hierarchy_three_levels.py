#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""H-05: a three-level hierarchy A <- B <- C composes the transforms and forwards events."""

import time

import numpy as np
import pytest

from scene_common.mqtt import PubSub
from tests.functional.common_hierarchy import (
  LINK_LIVE_TIMEOUT_S, apply_pose, camera_person, child_object, euler_to_matrix, object_ids,
  person_objects, pose_matrix)
from tests.utils.camera_boxes import normalized_to_pixel_box
from tests.utils.profiles import FULL_STACK
from tests.utils.spec import AUTH_CONTROLLER, FuncTestSpec

SCENESCAPE_SPEC = FuncTestSpec(profile=FULL_STACK, auth=AUTH_CONTROLLER)

OBJECT_ID = "h05-object"
OBJECT_POSITION = (2.0, 1.0, 0.0)
# Rotations and translations that do not commute, so a wrong composition order is visible.
C_TO_B = {"translation": [3.0, 0.0, 0.0], "rotation": [0.0, 0.0, 90.0], "scale": [1.0, 1.0, 1.0]}
B_TO_A = {"translation": [0.0, 7.0, 0.0], "rotation": [0.0, 0.0, -30.0], "scale": [1.0, 1.0, 1.0]}
TOLERANCE_M = 0.001
WINDOW_S = 3.0
PERSON_BOX_PX = normalized_to_pixel_box({"x": 0.56, "y": 0.0, "width": 0.24, "height": 0.49})
EVERYWHERE = [(-50.0, -50.0), (50.0, -50.0), (50.0, 50.0), (-50.0, 50.0)]


def matrix(pose):
  return pose_matrix(pose["translation"], euler_to_matrix(pose["rotation"]), pose["scale"])


def position_in(samples, oid=None):
  """Position of the newest object in *samples*, optionally with a given ID."""
  for sample in reversed(samples):
    for obj in person_objects(sample):
      if oid is None or obj["id"] == oid:
        return np.array(obj["translation"])
  return None


def shows(recorder, scene, expected, oid=None, since=0.0):
  position = position_in(recorder.samples(scene, since=since), oid)
  return position is not None and np.linalg.norm(position - expected) <= TOLERANCE_M


def events_from_c(hierarchy, recorder, a, b, c, camera_id, roi_uid):
  """Make C raise a region event and wait for it on A's event topic."""
  camera = hierarchy.camera(camera_id)
  # Present, then absent: both an enter and an exit event, whatever the start state.
  camera.start(lambda t: [camera_person(PERSON_BOX_PX)] if int(t / 2) % 2 == 0 else [])
  chain = f"{hierarchy.prefix}-b > {hierarchy.prefix}-c"
  found = recorder.wait_for(
    lambda: [s for s in recorder.samples(a, PubSub.EVENT)
             if s.data.get("metadata", {}).get("from_child_scene") == chain],
    LINK_LIVE_TIMEOUT_S)
  camera.stop()
  assert found, f"A never received an event from C attributed to '{chain}'"
  assert all(s.data["region_id"] == roi_uid for s in found)


@pytest.mark.test_name("NEX-T99005")
def test_three_levels(hierarchy):
  """C's object appears in B and A at the composed positions, and A drops it on unlink."""
  camera_id = hierarchy.camera_id()
  a = hierarchy.scene("a")
  b = hierarchy.scene("b")
  c = hierarchy.scene("c", cameras=[camera_id])
  roi_uid = hierarchy.region(c, "everywhere", EVERYWHERE)
  hierarchy.links.link(c, b, transform=C_TO_B, retrack=False)
  link_ba = hierarchy.links.link(b, a, transform=B_TO_A, retrack=False)

  in_b = apply_pose(matrix(C_TO_B), OBJECT_POSITION)
  in_a = apply_pose(matrix(B_TO_A), in_b)
  commuted = apply_pose(matrix(C_TO_B), apply_pose(matrix(B_TO_A), OBJECT_POSITION))
  assert np.linalg.norm(in_a - commuted) > 1.0, "The links must not commute"

  recorder = hierarchy.recorder([a, b], (PubSub.DATA_SCENE, PubSub.EVENT))
  feed = hierarchy.child(c)
  frame = lambda _t: [child_object(OBJECT_ID, *OBJECT_POSITION)]
  feed.start(frame)

  assert recorder.wait_for(lambda: shows(recorder, b, in_b, OBJECT_ID), LINK_LIVE_TIMEOUT_S), \
    f"B never showed C's object at {in_b.round(3).tolist()}"
  assert recorder.wait_for(lambda: shows(recorder, a, in_a, OBJECT_ID), LINK_LIVE_TIMEOUT_S), \
    f"A never showed C's object at {in_a.round(3).tolist()}"

  events_from_c(hierarchy, recorder, a, b, c, camera_id, roi_uid)

  hierarchy.links.set_retrack(link_ba, True)
  start = time.monotonic()
  assert recorder.wait_for(
    lambda: (object_ids(recorder.samples(a, since=start))
             and OBJECT_ID not in object_ids(recorder.samples(a, since=start))),
    LINK_LIVE_TIMEOUT_S), "A never showed a retracked object"
  assert OBJECT_ID in object_ids(recorder.samples(b, since=start)), \
    "B must keep C's identity while A retracks"
  assert OBJECT_ID not in object_ids(recorder.samples(a, since=start))

  hierarchy.links.unlink(link_ba)
  time.sleep(2.0)
  start = time.monotonic()
  time.sleep(WINDOW_S)
  assert recorder.samples(b, since=start), "B stopped receiving from C"
  assert not any(person_objects(s) for s in recorder.samples(a, since=start)), \
    "A still received objects after B was unlinked"
