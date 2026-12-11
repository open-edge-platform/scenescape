#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""H-13: a child that reports many objects at once."""

import time

import pytest

from tests.functional.common_hierarchy import child_object, person_objects, wait_for_link
from tests.utils.profiles import FULL_STACK
from tests.utils.spec import AUTH_CONTROLLER, FuncTestSpec

SCENESCAPE_SPEC = FuncTestSpec(profile=FULL_STACK, auth=AUTH_CONTROLLER)

OBJECT_COUNT = 100
GRID_SPACING_M = 2.0
WARM_UP_S = 5.0
RUN_S = 30.0
COMPLETE_SHARE = 0.95
EMPTY_FRAME_BUDGET_S = 1.0


def crowd(_t):
  return [child_object(f"h13-{index}", (index % 10) * GRID_SPACING_M,
                       (index // 10) * GRID_SPACING_M) for index in range(OBJECT_COUNT)]


@pytest.mark.test_name("NEX-T99013")
def test_many_child_objects(hierarchy):
  """The parent carries all of a 100-object child most of the time, and none after an empty frame."""
  parent = hierarchy.scene("parent")
  child = hierarchy.scene("child")
  hierarchy.links.link(child, parent, retrack=False)
  recorder = hierarchy.recorder([parent])
  feed = hierarchy.child(child)
  wait_for_link(recorder, feed, parent, objects_fn=crowd,
                is_live=lambda samples: any(person_objects(s) for s in samples))

  start = time.monotonic()
  feed.start(crowd)
  time.sleep(RUN_S)
  samples = [s for s in recorder.samples(parent, since=start) if s.received - start >= WARM_UP_S]
  assert samples, "Parent output stopped"
  expected = {f"h13-{index}" for index in range(OBJECT_COUNT)}
  complete = sum(1 for s in samples if expected <= {o["id"] for o in person_objects(s)})
  assert complete >= COMPLETE_SHARE * len(samples), \
    f"Only {complete} of {len(samples)} parent messages carried all {OBJECT_COUNT} objects"

  feed.start(lambda _t: [])
  assert recorder.wait_for(lambda: not person_objects(recorder.samples(parent)[-1]),
                           EMPTY_FRAME_BUDGET_S + 5), "An empty child frame left objects behind"
  feed.stop()
