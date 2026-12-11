#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""H-12: a region of the parent is triggered by an object that comes from a child."""

import time

import pytest

from scene_common.mqtt import PubSub
from tests.functional.common_hierarchy import (
  LINK_LIVE_TIMEOUT_S, child_object, person_objects, wait_for_link)
from tests.utils.profiles import FULL_STACK
from tests.utils.spec import AUTH_CONTROLLER, FuncTestSpec

SCENESCAPE_SPEC = FuncTestSpec(profile=FULL_STACK, auth=AUTH_CONTROLLER)

ROI_POINTS = [(0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0)]
# The link shifts the child by +10 m in x.
LINK_POSE = {"translation": [10.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0], "scale": [1.0, 1.0, 1.0]}
INSIDE_IN_CHILD = (-8.0, 2.0, 0.0)
OUTSIDE_IN_CHILD = (-8.0, 12.0, 0.0)
OBSERVATION_WINDOW_S = 6.0


def region_events(recorder, parent, roi_uid, since=0.0):
  return [s for s in recorder.samples(parent, PubSub.EVENT, since=since)
          if s.topic.get("region_id") == roi_uid]


@pytest.mark.test_name("NEX-T99012")
@pytest.mark.parametrize("retrack", [False, True], ids=["retrack-false", "retrack-true"])
def test_parent_region_triggered_by_child_object(hierarchy, retrack):
  """A child object outside the region raises nothing; entering it raises the parent's own event."""
  parent = hierarchy.scene("parent")
  child = hierarchy.scene("child")
  roi_uid = hierarchy.region(parent, "h12-region", ROI_POINTS)
  hierarchy.links.link(child, parent, transform=LINK_POSE, retrack=retrack)
  recorder = hierarchy.recorder([parent], (PubSub.DATA_SCENE, PubSub.EVENT))
  feed = hierarchy.child(child)
  position = {"value": OUTSIDE_IN_CHILD}
  frame = lambda _t: [child_object("h12", *position["value"])]

  wait_for_link(recorder, feed, parent, objects_fn=frame,
                is_live=lambda samples: any(person_objects(s) for s in samples))
  feed.start(frame)
  start = time.monotonic()
  time.sleep(OBSERVATION_WINDOW_S)
  assert not region_events(recorder, parent, roi_uid, since=start), \
    "An object outside the region raised an event"

  position["value"] = INSIDE_IN_CHILD
  events = recorder.wait_for(lambda: region_events(recorder, parent, roi_uid, since=start),
                             LINK_LIVE_TIMEOUT_S)
  assert events, "An object inside the region raised no event on the parent"
  for event in events:
    assert "from_child_scene" not in event.data.get("metadata", {}), \
      "The parent's own region event is attributed to a child"
  assert any(event.data.get("entered") for event in events), \
    "No event reported an object entering the region"
