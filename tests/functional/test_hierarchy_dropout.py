#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""H-06: a child that stops publishing, resumes, or reports an empty frame."""

import time

import pytest

from tests.functional.common_hierarchy import (
  child_object, object_ids, person_objects, wait_for_link)
from tests.utils.profiles import FULL_STACK
from tests.utils.spec import AUTH_CONTROLLER, FuncTestSpec

SCENESCAPE_SPEC = FuncTestSpec(profile=FULL_STACK, auth=AUTH_CONTROLLER)

CHILD_ID = "h06-object"
SILENT_FROM_S = 4.0
RESUME_AT_S = 9.0
EMPTY_FROM_S = 14.0
END_S = 17.0
LEAVE_BUDGET_S = 2.0
EMPTY_FRAME_BUDGET_S = 0.5


def child_frame(t):
  """Objects while active, nothing (silence) while stopped, an explicit empty frame at the end."""
  if t < SILENT_FROM_S or RESUME_AT_S <= t < EMPTY_FROM_S:
    return [child_object(CHILD_ID, 5.0 + 0.2 * t, 5.0)]
  if t >= EMPTY_FROM_S:
    return []
  return None


def has_child(sample):
  return CHILD_ID in {o["id"] for o in person_objects(sample)}


@pytest.mark.test_name("NEX-T99006")
@pytest.mark.parametrize("parent_has_camera", [False, True], ids=["cameraless-parent", "camera-parent"])
def test_child_dropout_and_recovery(hierarchy, parent_has_camera):
  """Silence removes the child's objects, resuming brings them back, an empty frame clears them."""
  camera_id = hierarchy.camera_id()
  parent = hierarchy.scene("parent", cameras=[camera_id] if parent_has_camera else [])
  child = hierarchy.scene("child")
  hierarchy.links.link(child, parent, retrack=False)
  recorder = hierarchy.recorder([parent])
  feed = hierarchy.child(child)
  if parent_has_camera:
    # Camera traffic keeps the parent publishing while the child is silent.
    hierarchy.camera(camera_id).start(lambda _t: [])

  wait_for_link(recorder, feed, parent, objects_fn=child_frame_active,
                is_live=lambda samples: any(has_child(s) for s in samples))

  start = time.monotonic()
  feed.start(child_frame)
  time.sleep(END_S + 1.0)
  feed.stop()
  samples = recorder.samples(parent, since=start)
  at = lambda s: s.received - start

  assert object_ids(samples) == {CHILD_ID}, "retrack=False must keep the child's ID"
  assert any(has_child(s) for s in samples if at(s) < SILENT_FROM_S)

  silent = [s for s in samples if SILENT_FROM_S + LEAVE_BUDGET_S <= at(s) < RESUME_AT_S]
  assert not any(has_child(s) for s in silent), "Child objects outlived the child's silence"
  if parent_has_camera:
    assert silent, "The camera-driven parent stopped publishing"

  assert any(has_child(s) for s in samples if RESUME_AT_S <= at(s) <= RESUME_AT_S + LEAVE_BUDGET_S), \
    "Child objects did not return after the child resumed"

  empty_frame = [s for s in samples if at(s) >= EMPTY_FROM_S + EMPTY_FRAME_BUDGET_S]
  assert empty_frame, "No parent output followed the empty child frame"
  assert not any(has_child(s) for s in empty_frame), "An empty child frame left objects behind"


def child_frame_active(t):
  return [child_object(CHILD_ID, 5.0, 5.0)]
