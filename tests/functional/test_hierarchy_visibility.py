#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""H-09: visibility of child-derived objects is decided by the parent's own cameras."""

import time

import numpy as np
import pytest

from tests.conftest import DEMO_CAMERA_TRANSFORMS
from tests.functional.common_hierarchy import LINK_LIVE_TIMEOUT_S, child_object, person_objects
from tests.utils.profiles import FULL_STACK
from tests.utils.spec import AUTH_CONTROLLER, FuncTestSpec

SCENESCAPE_SPEC = FuncTestSpec(profile=FULL_STACK, auth=AUTH_CONTROLLER)

FAR_AWAY_M = 100.0
# The four map points the demo camera is calibrated with: the camera sees their centre.
_MAP_POINTS = DEMO_CAMERA_TRANSFORMS[8:]
INSIDE = (sum(_MAP_POINTS[0::2]) / 4, sum(_MAP_POINTS[1::2]) / 4, 0.0)
OUTSIDE = (INSIDE[0] + FAR_AWAY_M, INSIDE[1] + FAR_AWAY_M, 0.0)
NEAR_TOLERANCE_M = 0.5
WARM_UP_S = 2.0
WINDOW_S = 3.0


def near(obj, position):
  return np.linalg.norm(np.array(obj["translation"][:2]) - np.array(position[:2])) <= NEAR_TOLERANCE_M


@pytest.mark.test_name("NEX-T99009")
@pytest.mark.parametrize("retrack", [False, True], ids=["retrack-false", "retrack-true"])
@pytest.mark.parametrize("parent_has_camera", [True, False],
                         ids=["camera-parent", "cameraless-parent"])
def test_visibility_in_hierarchy(hierarchy, retrack, parent_has_camera):
  """Only the parent's own cameras appear in visibility, and only for what they can see."""
  parent_camera = hierarchy.camera_id()
  parent = hierarchy.scene("parent", cameras=[parent_camera] if parent_has_camera else [])
  child_camera = hierarchy.camera_id("child")
  child = hierarchy.scene("child", cameras=[child_camera])
  recorder = hierarchy.recorder([parent])
  if parent_has_camera:
    # Empty camera frames keep the parent publishing; the camera never sees anyone.
    hierarchy.camera(parent_camera).start(lambda _t: [])

  hierarchy.links.link(child, parent, retrack=retrack)
  feed = hierarchy.child(child)
  feed.start(lambda _t: [child_object("h09-in", *INSIDE), child_object("h09-out", *OUTSIDE)])
  assert recorder.wait_for(
    lambda: any(len(person_objects(s)) == 2 for s in recorder.samples(parent)),
    LINK_LIVE_TIMEOUT_S), "Parent never showed both child objects"
  time.sleep(WARM_UP_S)
  start = time.monotonic()
  time.sleep(WINDOW_S)

  window = recorder.samples(parent, since=start)
  assert window, "Parent output stopped"
  seen_inside = seen_outside = 0
  for sample in window:
    for obj in person_objects(sample):
      assert child_camera not in obj["visibility"], "A child camera showed up in visibility"
      if near(obj, INSIDE):
        seen_inside += 1
        assert obj["visibility"] == ([parent_camera] if parent_has_camera else []), obj["visibility"]
      elif near(obj, OUTSIDE):
        seen_outside += 1
        assert obj["visibility"] == [], obj["visibility"]
  assert seen_inside and seen_outside, "Parent did not keep both objects in the window"
