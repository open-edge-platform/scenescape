#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""H-01: a publisher that is not linked as a child is never ingested."""

import pytest

from tests.functional.common_hierarchy import (
  LINK_LIVE_TIMEOUT_S, child_object, camera_person, object_ids, person_objects)
from tests.utils.camera_boxes import normalized_to_pixel_box
from tests.utils.profiles import FULL_STACK
from tests.utils.spec import AUTH_CONTROLLER, FuncTestSpec

SCENESCAPE_SPEC = FuncTestSpec(profile=FULL_STACK, auth=AUTH_CONTROLLER)

S2_OBJECT_ID = "h01-s2-object"
# Far from anything the camera sees, so a merge cannot explain a missing object.
S2_POSITION = (30.0, 30.0)
OBSERVATION_WINDOW_S = 5
PERSON_BOX_PX = normalized_to_pixel_box({"x": 0.56, "y": 0.0, "width": 0.24, "height": 0.49})


@pytest.mark.test_name("NEX-T99001")
def test_unlinked_publisher_is_not_ingested(hierarchy):
  """Demo ignores S2's output until S2 is linked under it, and ingests it afterwards."""
  camera_id = hierarchy.camera_id()
  demo = hierarchy.scene("demo", cameras=[camera_id])
  s2 = hierarchy.scene("s2")
  recorder = hierarchy.recorder([demo])
  camera = hierarchy.camera(camera_id)
  s2_feed = hierarchy.child(s2)

  camera.start(lambda _t: [camera_person(PERSON_BOX_PX)])
  assert recorder.wait_for(
    lambda: any(len(person_objects(s)) == 1 for s in recorder.samples(demo)), 30), \
    "Demo never reported the camera's person"

  recorder.clear()
  s2_feed.run_for(OBSERVATION_WINDOW_S, lambda _t: [child_object(S2_OBJECT_ID, *S2_POSITION)])
  window = recorder.samples(demo)
  assert len(window) >= OBSERVATION_WINDOW_S * 5, "Demo output went quiet during the window"
  assert all(len(person_objects(s)) == 1 for s in window), \
    f"Demo reported other than exactly one object: {[len(person_objects(s)) for s in window]}"
  assert len(object_ids(window)) == 1, "The camera's person changed identity"
  assert S2_OBJECT_ID not in object_ids(window)

  hierarchy.links.link(s2, demo, retrack=False)
  s2_feed.start(lambda _t: [child_object(S2_OBJECT_ID, *S2_POSITION)])
  assert recorder.wait_for(lambda: S2_OBJECT_ID in object_ids(recorder.samples(demo)),
                           LINK_LIVE_TIMEOUT_S), "S2's object never reached Demo after linking"
  latest = recorder.samples(demo)[-1]
  assert S2_OBJECT_ID in {o["id"] for o in person_objects(latest)}
  assert len(person_objects(latest)) == 2
