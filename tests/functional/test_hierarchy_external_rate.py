#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""H-10: external_update_rate limits what a child publishes to its parent."""

import time

import pytest

from scene_common.mqtt import PubSub
from tests.functional.common_hierarchy import (
  LINK_LIVE_TIMEOUT_S, camera_person, person_objects)
from tests.utils.camera_boxes import normalized_to_pixel_box
from tests.utils.profiles import FULL_STACK
from tests.utils.spec import AUTH_CONTROLLER, FuncTestSpec

SCENESCAPE_SPEC = FuncTestSpec(profile=FULL_STACK, auth=AUTH_CONTROLLER)

PERSON_BOX_PX = normalized_to_pixel_box({"x": 0.56, "y": 0.0, "width": 0.24, "height": 0.49})
CAMERA_RATE_HZ = 30.0
# 30 first so that lowering the rate afterwards is measurable.
RATES_HZ = (30.0, 5.0, 10.0)
SETTLE_S = 2.0
MEASURE_S = 5.0
CONTINUITY_S = 10.0
MAX_GAP_S = 1.0


def measured_rate(recorder, child):
  time.sleep(SETTLE_S)
  start = time.monotonic()
  time.sleep(MEASURE_S)
  return len(recorder.samples(child, PubSub.DATA_EXTERNAL, since=start)) / MEASURE_S


def child_with_camera(hierarchy):
  camera_id = hierarchy.camera_id()
  child = hierarchy.scene("child", cameras=[camera_id])
  hierarchy.camera(camera_id, CAMERA_RATE_HZ).start(lambda _t: [camera_person(PERSON_BOX_PX)])
  return child


def check_rate(hierarchy):
  child = child_with_camera(hierarchy)
  recorder = hierarchy.recorder([child], (PubSub.DATA_EXTERNAL,))
  assert recorder.wait_for(
    lambda: recorder.samples(child, PubSub.DATA_EXTERNAL), LINK_LIVE_TIMEOUT_S), \
    "The child never published on its external topic"
  rates = {}
  for target in RATES_HZ:
    hierarchy.set_scene(child, {"external_update_rate": target})
    rates[target] = measured_rate(recorder, child)
    assert 0.5 * target <= rates[target] <= 2 * target, \
      f"Measured {rates[target]:.1f} Hz for a target of {target} Hz"
  assert rates[5.0] < rates[30.0], f"Lowering the rate did not lower the output: {rates}"


def check_continuity(hierarchy, retrack):
  parent = hierarchy.scene("parent")
  child = child_with_camera(hierarchy)
  hierarchy.set_scene(child, {"external_update_rate": 5.0})
  hierarchy.links.link(child, parent, retrack=retrack)
  recorder = hierarchy.recorder([parent])
  assert recorder.wait_for(
    lambda: any(person_objects(s) for s in recorder.samples(parent)), LINK_LIVE_TIMEOUT_S), \
    "The child's object never reached the parent"
  time.sleep(SETTLE_S)
  start = time.monotonic()
  time.sleep(CONTINUITY_S)
  window = recorder.samples(parent, since=start)
  assert window, "Parent output stopped"
  assert all(person_objects(s) for s in window), "The object vanished from some parent outputs"
  times = [start] + [s.received for s in window] + [start + CONTINUITY_S]
  gaps = [b - a for a, b in zip(times, times[1:])]
  assert max(gaps) <= MAX_GAP_S, f"Parent output paused for {max(gaps):.2f}s"


@pytest.mark.test_name("NEX-T99010")
@pytest.mark.parametrize("case", ["rate", "continuity-retrack-false", "continuity-retrack-true"])
def test_external_update_rate(hierarchy, case):
  """The measured external rate follows the setting, and a 5 Hz child stays continuous."""
  if case == "rate":
    check_rate(hierarchy)
  else:
    check_continuity(hierarchy, retrack=case.endswith("true"))
