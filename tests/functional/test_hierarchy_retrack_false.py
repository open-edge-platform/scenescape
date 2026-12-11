#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""H-04: with retrack=False the parent keeps the child's identity and kinematics."""

import math
import time

import pytest

from scene_common.mqtt import PubSub
from tests.functional.common_hierarchy import (
  child_object, compose_rotation, euler_to_matrix, object_ids,
  person_objects, same_rotation, wait_for_link)
from tests.utils.log import get_logger
from tests.utils.profiles import FULL_STACK
from tests.utils.spec import AUTH_CONTROLLER, FuncTestSpec

SCENESCAPE_SPEC = FuncTestSpec(profile=FULL_STACK, auth=AUTH_CONTROLLER)

log = get_logger(__name__)

CHILD_ID = "h04-object"
LINK_POSE = {"translation": [10.0, 0.0, 0.0], "rotation": [0.0, 0.0, 90.0], "scale": [1.0, 1.0, 1.0]}
CHILD_QUATERNION = [math.sin(math.radians(10)), 0.0, 0.0, math.cos(math.radians(10))]
ANGULAR_VELOCITY = [0.0, 0.0, 0.2]
UNCERTAINTY = {
  "translation": [0.01, 0, 0, 0, 0.01, 0, 0, 0, 0.02],
  "velocity": [0.05, 0, 0, 0, 0.05, 0, 0, 0, 0.05],
}
METADATA = {"owner": "h04-child"}
CONFIDENCE = 0.8
RUN_S = 3.0


def child_frame(t):
  return [child_object(
    CHILD_ID, 1.0 + t, 2.0, velocity=[1.0, 0.0, 0.0], rotation=CHILD_QUATERNION,
    angular_velocity=ANGULAR_VELOCITY, uncertainty=UNCERTAINTY, metadata=dict(METADATA),
    confidence=CONFIDENCE)]


@pytest.mark.test_name("NEX-T99004")
@pytest.mark.parametrize("retrack", [False, True], ids=["retrack-false", "retrack-true"])
def test_retrack_false_preserves_identity(hierarchy, retrack):
  """retrack=False carries ID, orientation and the child's own fields; retrack=True drops the ID."""
  parent = hierarchy.scene("parent")
  child = hierarchy.scene("child")
  hierarchy.links.link(child, parent, transform=LINK_POSE, retrack=retrack)
  recorder = hierarchy.recorder([parent], (PubSub.DATA_SCENE, PubSub.DATA_REGULATED))
  feed = hierarchy.child(child)
  wait_for_link(recorder, feed, parent)

  recorder.clear()
  feed.run_for(RUN_S, child_frame)
  time.sleep(1.0)
  scene = recorder.samples(parent, PubSub.DATA_SCENE)
  regulated = recorder.samples(parent, PubSub.DATA_REGULATED)
  assert object_ids(scene), "Parent never showed a child-derived object"

  if retrack:
    assert CHILD_ID not in object_ids(scene) | object_ids(regulated), \
      "The child's ID reached the parent although it retracks"
    return

  expected_rotation = compose_rotation(euler_to_matrix(LINK_POSE["rotation"]), CHILD_QUATERNION)
  for samples in (scene, regulated):
    assert object_ids(samples) == {CHILD_ID}, object_ids(samples)
    for sample in samples:
      for obj in person_objects(sample):
        assert same_rotation(obj["rotation"], expected_rotation), obj["rotation"]
        assert obj["confidence"] == pytest.approx(CONFIDENCE)

  for sample in scene:
    for obj in person_objects(sample):
      assert obj["angular_velocity"] == ANGULAR_VELOCITY
      assert obj["uncertainty"] == UNCERTAINTY
      assert obj["metadata"].items() >= METADATA.items()
      assert "reid" not in obj["metadata"]
  # Recorded for the follow-up decision on which child fields survive (OQ-5).
  log.info("Child-derived fields on the parent: %s", sorted(person_objects(scene[-1])[0]))
