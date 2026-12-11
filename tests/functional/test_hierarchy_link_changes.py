#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""H-08: link, relink, unlink and toggle retrack at runtime while the child keeps publishing."""

import time

import numpy as np

import pytest

from tests.functional.common_hierarchy import (
  LINK_LIVE_TIMEOUT_S, apply_pose, child_object, euler_to_matrix, object_ids, person_objects,
  pose_matrix)
from tests.utils.profiles import FULL_STACK
from tests.utils.spec import AUTH_CONTROLLER, FuncTestSpec

SCENESCAPE_SPEC = FuncTestSpec(profile=FULL_STACK, auth=AUTH_CONTROLLER)

CHILD_ID = "h08-object"
POSITION = (1.0, 2.0, 0.0)
FIRST = {"translation": [10.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0], "scale": [1.0, 1.0, 1.0]}
SECOND = {"translation": [0.0, -4.0, 0.0], "rotation": [0.0, 0.0, 90.0], "scale": [1.0, 1.0, 1.0]}
THIRD = {"translation": [-6.0, 3.0, 0.0], "rotation": [0.0, 0.0, 180.0], "scale": [1.0, 1.0, 1.0]}
TOLERANCE_M = 0.001
OBSERVATION_WINDOW_S = 4.0
UNLINK_GRACE_S = 2.0


def expected(pose):
  return apply_pose(pose_matrix(pose["translation"], euler_to_matrix(pose["rotation"]),
                                pose["scale"]), POSITION)


def newest_object(recorder, parent, since):
  for sample in reversed(recorder.samples(parent, since=since)):
    objects = person_objects(sample)
    if objects:
      return objects[0]
  return None


def at_pose(recorder, parent, pose):
  """Wait until the parent shows the child's object where *pose* puts it. Returns the object."""
  start = time.monotonic()
  target = expected(pose)

  def _shown():
    obj = newest_object(recorder, parent, start)
    if obj is not None and obj["id"] == CHILD_ID \
       and np.linalg.norm(np.array(obj["translation"]) - target) <= TOLERANCE_M:
      return obj
    return None

  obj = recorder.wait_for(_shown, LINK_LIVE_TIMEOUT_S)
  assert obj, f"Parent never showed the object at {target.round(3).tolist()}: " \
    f"{newest_object(recorder, parent, start)}"
  return obj


@pytest.mark.test_name("NEX-T99008")
def test_link_changes_at_runtime(hierarchy):
  """Linking, relinking, toggling retrack and unlinking take effect while the child publishes."""
  parent = hierarchy.scene("parent")
  child = hierarchy.scene("child")
  recorder = hierarchy.recorder([parent])
  hierarchy.child(child).start(lambda _t: [child_object(CHILD_ID, *POSITION)])

  # Before the link nothing of the child may show up.
  time.sleep(OBSERVATION_WINDOW_S)
  assert not any(person_objects(s) for s in recorder.samples(parent))

  link = hierarchy.links.link(child, parent, transform=FIRST, retrack=False)
  at_pose(recorder, parent, FIRST)

  hierarchy.links.set_transform(link, "euler", [*SECOND["translation"], *SECOND["rotation"],
                                                *SECOND["scale"]])
  at_pose(recorder, parent, SECOND)

  hierarchy.links.set_retrack(link, True)
  start = time.monotonic()
  assert recorder.wait_for(
    lambda: object_ids(recorder.samples(parent, since=start))
    and CHILD_ID not in object_ids(recorder.samples(parent, since=start)),
    LINK_LIVE_TIMEOUT_S), "Toggling retrack on did not change the identity"

  hierarchy.links.set_retrack(link, False)
  at_pose(recorder, parent, SECOND)

  hierarchy.links.unlink(link)
  time.sleep(UNLINK_GRACE_S)
  start = time.monotonic()
  time.sleep(OBSERVATION_WINDOW_S)
  assert not any(person_objects(s) for s in recorder.samples(parent, since=start)), \
    "A child-derived object appeared after unlinking"

  hierarchy.links.link(child, parent, transform=THIRD, retrack=False)
  at_pose(recorder, parent, THIRD)
