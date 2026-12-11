#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""H-03: one physical object seen by several sources is one object when the parent retracks.

All inputs are wire level except the parent's camera in the own-camera case. The last case
pins the documented difference: with retrack=False nothing is merged.
"""

import time

import pytest

from tests.functional.common_hierarchy import (
  LINK_LIVE_TIMEOUT_S, camera_person, child_object, object_ids, person_objects)
from tests.utils.camera_boxes import normalized_to_pixel_box
from tests.utils.profiles import FULL_STACK
from tests.utils.spec import AUTH_CONTROLLER, FuncTestSpec

SCENESCAPE_SPEC = FuncTestSpec(profile=FULL_STACK, auth=AUTH_CONTROLLER)

WARM_UP_S = 2.5
WINDOW_S = 3.0
PERSON_BOX_PX = normalized_to_pixel_box({"x": 0.56, "y": 0.0, "width": 0.24, "height": 0.49})
SPEED_MPS = 1.0

def shared(t):
  return (5.0 + SPEED_MPS * t, 5.0)


def only_c1(t):
  return (-10.0 + 0.5 * t, 15.0)


def only_c2(t):
  return (20.0, -15.0 + 0.5 * t)


def observe(recorder, parent, objects_present, seconds=WINDOW_S):
  """Samples of the parent over a window that starts once *objects_present* holds."""
  assert recorder.wait_for(
    lambda: any(objects_present(person_objects(s)) for s in recorder.samples(parent)),
    LINK_LIVE_TIMEOUT_S), "Parent never reached the expected state"
  time.sleep(WARM_UP_S)
  start = time.monotonic()
  time.sleep(seconds)
  window = recorder.samples(parent, since=start)
  assert len(window) >= seconds * 5, "Parent output went quiet"
  return window


def two_children(hierarchy, retrack):
  parent = hierarchy.scene("parent")
  children = [hierarchy.scene("c1"), hierarchy.scene("c2")]
  for child in children:
    hierarchy.links.link(child, parent, retrack=retrack)
  recorder = hierarchy.recorder([parent])
  return parent, recorder, [hierarchy.child(c) for c in children]


def overlap(hierarchy):
  parent, recorder, (c1, c2) = two_children(hierarchy, retrack=True)
  c1.start(lambda t: [child_object("c1-s", *shared(t)), child_object("c1-a", *only_c1(t))])
  c2.start(lambda t: [child_object("c2-s", *shared(t)), child_object("c2-b", *only_c2(t))])
  window = observe(recorder, parent, lambda objs: len(objs) == 3)
  assert all(len(person_objects(s)) == 3 for s in window), \
    [len(person_objects(s)) for s in window]
  child_ids = {"c1-s", "c2-s", "c1-a", "c2-b"}
  assert not object_ids(window) & child_ids, "A child's ID leaked into the parent"
  shared_ids = {o["id"] for s in window for o in person_objects(s)
                if abs(o["translation"][1] - 5.0) < 1.0}
  assert len(shared_ids) == 1, f"The shared person changed ID: {shared_ids}"


def handover(hierarchy):
  parent, recorder, (c1, c2) = two_children(hierarchy, retrack=True)

  def walker(oid, active):
    return lambda t: [child_object(oid, SPEED_MPS * t, 0.0)] if active(t) else []

  c1.start(walker("c1-p", lambda t: t < 6.0))
  c2.start(walker("c2-p", lambda t: t >= 4.0))
  assert recorder.wait_for(lambda: object_ids(recorder.samples(parent)), LINK_LIVE_TIMEOUT_S)
  time.sleep(WARM_UP_S)
  start = time.monotonic()
  time.sleep(8.0)
  window = recorder.samples(parent, since=start)
  assert all(len(person_objects(s)) == 1 for s in window), \
    [len(person_objects(s)) for s in window]
  assert len(object_ids(window)) == 1, f"The person changed ID: {object_ids(window)}"


def own_camera(hierarchy):
  camera_id = hierarchy.camera_id()
  parent = hierarchy.scene("parent", cameras=[camera_id])
  child = hierarchy.scene("c1")
  recorder = hierarchy.recorder([parent])
  camera = hierarchy.camera(camera_id)
  camera.start(lambda _t: [camera_person(PERSON_BOX_PX)])
  assert recorder.wait_for(
    lambda: any(len(person_objects(s)) == 1 for s in recorder.samples(parent)), 30)
  time.sleep(WARM_UP_S)
  position = person_objects(recorder.samples(parent)[-1])[0]["translation"]

  hierarchy.links.link(child, parent, retrack=True)
  feed = hierarchy.child(child)
  active = lambda t: t < 4.0 or t >= 7.0
  feed.start(lambda t: [child_object("c1-p", *position)] if active(t) else [])
  time.sleep(WARM_UP_S)
  start = time.monotonic()
  time.sleep(9.0)
  window = recorder.samples(parent, since=start)
  assert all(len(person_objects(s)) == 1 for s in window), \
    [len(person_objects(s)) for s in window]
  assert len(object_ids(window)) == 1, f"The person changed ID: {object_ids(window)}"


def parallel(hierarchy):
  parent = hierarchy.scene("parent")
  child = hierarchy.scene("c1")
  hierarchy.links.link(child, parent, retrack=True)
  recorder = hierarchy.recorder([parent])
  hierarchy.child(child).start(lambda t: [
    child_object("c1-left", SPEED_MPS * t, 0.0), child_object("c1-right", SPEED_MPS * t, 1.0)])
  window = observe(recorder, parent, lambda objs: len(objs) == 2)
  assert all(len(person_objects(s)) == 2 for s in window), \
    f"Two people one metre apart were merged: {[len(person_objects(s)) for s in window]}"


def no_retrack_overlap(hierarchy):
  parent, recorder, (c1, c2) = two_children(hierarchy, retrack=False)
  c1.start(lambda t: [child_object("c1-s", *shared(t)), child_object("c1-a", *only_c1(t))])
  c2.start(lambda t: [child_object("c2-s", *shared(t)), child_object("c2-b", *only_c2(t))])
  window = observe(recorder, parent, lambda objs: len(objs) == 4)
  expected = {"c1-s", "c2-s", "c1-a", "c2-b"}
  assert all({o["id"] for o in person_objects(s)} == expected for s in window), \
    [sorted(o["id"] for o in person_objects(s)) for s in window[:3]]


SCENARIOS = {
  "overlap": overlap,
  "handover": handover,
  "own_camera": own_camera,
  "parallel": parallel,
  "no_retrack_overlap": no_retrack_overlap,
}


@pytest.mark.test_name("NEX-T99003")
@pytest.mark.parametrize("case", SCENARIOS)
def test_one_object_from_several_sources(hierarchy, case):
  """Overlap, handover, own camera and parallel walkers; retrack=False keeps every source."""
  SCENARIOS[case](hierarchy)
