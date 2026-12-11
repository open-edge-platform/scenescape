#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""H-02: the link transform maps child objects into the parent frame."""

import math
import time

import numpy as np
import pytest

from tests.functional.common_hierarchy import (
  LINK_LIVE_TIMEOUT_S, PERSON_SIZE, apply_pose, child_object, compose_rotation,
  euler_to_matrix, matrix_to_quaternion, person_objects, pose_matrix, same_rotation)
from tests.utils.profiles import FULL_STACK
from tests.utils.spec import AUTH_CONTROLLER, FuncTestSpec

SCENESCAPE_SPEC = FuncTestSpec(profile=FULL_STACK, auth=AUTH_CONTROLLER)

CHILD_ID = "h02-object"
CHILD_POSITION = (1.5, -2.0, 0.4)
CHILD_QUATERNION = (0.0, 0.0, math.sin(math.radians(15)), math.cos(math.radians(15)))
EXACT_TOLERANCE_M = 0.001
RETRACK_TOLERANCE_M = 0.1
STABLE_S = 1.0

# translation, euler degrees (intrinsic X-Y-Z), scale
POSES = {
  "translation": ((5.0, -3.0, 1.0), (0.0, 0.0, 0.0), (1.0, 1.0, 1.0)),
  "yaw90": ((10.0, 0.0, 0.0), (0.0, 0.0, 90.0), (1.0, 1.0, 1.0)),
  "yaw90_scale2": ((10.0, 0.0, 0.0), (0.0, 0.0, 90.0), (2.0, 2.0, 2.0)),
  "three_axis": ((-4.0, 6.0, 0.5), (30.0, -20.0, 50.0), (1.0, 1.0, 1.0)),
}
# A second pose per case: a link transform that is ignored cannot pass the change.
CHANGED_POSE = ((-7.0, 2.0, 0.0), (0.0, 0.0, -45.0), (1.0, 1.0, 1.0))

EXACT_CASES = [("matrix", pose, False) for pose in POSES] \
  + [("euler", pose, False) for pose in POSES] \
  + [("quaternion", pose, False) for pose in POSES]
RETRACK_CASES = [("euler", pose, True) for pose in POSES]


def link_values(transform_type, pose):
  """Raw ``transform1..N`` values that express *pose* in the given link transform type."""
  translation, degrees, scale = pose
  rotation = euler_to_matrix(degrees)
  if transform_type == "matrix":
    return pose_matrix(translation, rotation, scale).flatten().tolist()
  if transform_type == "euler":
    return [*translation, *degrees, *scale]
  return [*translation, *matrix_to_quaternion(rotation), *scale]


def expected_state(pose):
  translation, degrees, scale = pose
  rotation = euler_to_matrix(degrees)
  return (apply_pose(pose_matrix(translation, rotation, scale), CHILD_POSITION),
          compose_rotation(rotation, CHILD_QUATERNION))


def matches(obj, expected_translation, expected_rotation, tolerance, check_rotation):
  if np.linalg.norm(np.array(obj["translation"]) - expected_translation) > tolerance:
    return False
  return not check_rotation or same_rotation(obj["rotation"], expected_rotation)


def latest_match(recorder, parent, since, retrack, expected_translation, expected_rotation):
  """The parent's newest object when it equals the expectation, else None."""
  for sample in reversed(recorder.samples(parent, since=since)):
    objects = [o for o in person_objects(sample) if retrack or o["id"] == CHILD_ID]
    if objects:
      tolerance = RETRACK_TOLERANCE_M if retrack else EXACT_TOLERANCE_M
      ok = matches(objects[0], expected_translation, expected_rotation, tolerance, not retrack)
      return objects[0] if ok else None
  return None


def settle_on(recorder, parent, retrack, pose):
  """Wait for the parent to show *pose*'s result, then require it to stay."""
  translation, rotation = expected_state(pose)
  start = time.monotonic()
  assert recorder.wait_for(
    lambda: latest_match(recorder, parent, start, retrack, translation, rotation),
    LINK_LIVE_TIMEOUT_S), (
      f"Parent never showed translation {translation.round(3).tolist()} "
      f"rotation {np.round(rotation, 3).tolist()}; last: "
      f"{[o for s in recorder.samples(parent)[-1:] for o in person_objects(s)]}")
  stable_from = time.monotonic()
  time.sleep(STABLE_S)
  later = recorder.samples(parent, since=stable_from)
  assert later, "Parent output stopped"
  tolerance = RETRACK_TOLERANCE_M if retrack else EXACT_TOLERANCE_M
  for sample in later:
    for obj in person_objects(sample):
      assert matches(obj, translation, rotation, tolerance, not retrack), obj
      assert retrack or obj["size"] == PERSON_SIZE


@pytest.mark.test_name("NEX-T99002")
@pytest.mark.parametrize("transform_type,pose_name,retrack", EXACT_CASES + RETRACK_CASES,
                         ids=lambda v: str(v))
def test_link_transform(hierarchy, transform_type, pose_name, retrack):
  """Parent output equals the independently computed pose, and follows a changed link."""
  parent = hierarchy.scene("parent")
  child = hierarchy.scene("child")
  link = hierarchy.links.link(child, parent, retrack=retrack)
  hierarchy.links.set_transform(link, transform_type, link_values(transform_type, POSES[pose_name]))
  recorder = hierarchy.recorder([parent])
  feed = hierarchy.child(child)
  feed.start(lambda _t: [child_object(
    CHILD_ID, *CHILD_POSITION, rotation=list(CHILD_QUATERNION))])

  settle_on(recorder, parent, retrack, POSES[pose_name])

  hierarchy.links.set_transform(link, transform_type, link_values(transform_type, CHANGED_POSE))
  settle_on(recorder, parent, retrack, CHANGED_POSE)
