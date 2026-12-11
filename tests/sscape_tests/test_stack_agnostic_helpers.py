#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the helpers that run one black-box test on both tracking stacks."""

import pytest

from tests.utils.camera_boxes import (
  box_height, normalized_to_pixel_box, pixel_to_normalized_box, set_box_y, to_pixel_boxes)
from tests.utils.profiles import (
  COMPOSE, FULL_STACK, FULL_STACK_TRACKER, REID_NO_VIDEO, TRACK_ANNOTATION_TRACKER,
  tracker_variant)
from tests.utils.stacks import both_stacks, tracker_marks

SCENE_COMPOSE = f"{COMPOSE}/compose.scene.yml"
TRACKER_COMPOSE = f"{COMPOSE}/compose.tracker.yml"


def test_tracker_variant_replaces_scene_controller():
  assert SCENE_COMPOSE in FULL_STACK.compose_files
  assert SCENE_COMPOSE not in FULL_STACK_TRACKER.compose_files
  assert FULL_STACK_TRACKER.compose_files[-1] == TRACKER_COMPOSE
  assert "scene" not in FULL_STACK_TRACKER.wait_for
  assert "tracker" in FULL_STACK_TRACKER.wait_for
  assert "scene" in FULL_STACK.wait_for


def test_tracker_variant_keeps_other_services_and_appends_overrides():
  override = f"{COMPOSE}/compose.override-example.yml"
  variant = tracker_variant(FULL_STACK, extra_compose_files=(override,))
  assert variant.compose_files[-2:] == (TRACKER_COMPOSE, override)
  assert variant.name == "full_stack_tracker"
  assert set(variant.wait_for) == (set(FULL_STACK.wait_for) - {"scene"}) | {"tracker"}


def test_tracker_variant_matches_track_annotation_profile():
  assert TRACK_ANNOTATION_TRACKER.name == "track_annotation_tracker"
  assert TRACK_ANNOTATION_TRACKER.compose_files[-1] == TRACKER_COMPOSE
  assert SCENE_COMPOSE not in TRACK_ANNOTATION_TRACKER.compose_files


def test_tracker_variant_rejects_profile_without_scene_controller():
  with pytest.raises(ValueError):
    tracker_variant(FULL_STACK_TRACKER)
  # The ReID profile uses compose.scene-reid.yml, which has no Tracker equivalent.
  with pytest.raises(ValueError):
    tracker_variant(REID_NO_VIDEO)


def test_tracker_marks_by_parity_state():
  assert tracker_marks("required") == ()
  (xfail,) = tracker_marks("xfail:phase 2")
  assert xfail.name == "xfail" and xfail.kwargs["strict"] is True
  assert "phase 2" in xfail.kwargs["reason"]
  (skip,) = tracker_marks("skip:ReID follows later")
  assert skip.name == "skip" and skip.kwargs["reason"] == "ReID follows later"


@pytest.mark.parametrize("state", ["", "xfail", "xfail:", "skip:", "maybe", "Required"])
def test_tracker_marks_rejects_malformed_state(state):
  with pytest.raises(ValueError):
    tracker_marks(state)


def test_both_stacks_parametrizes_controller_and_tracker():
  decorator = both_stacks(FULL_STACK, tracker="xfail:phase 2")
  assert decorator.name == "parametrize"
  argnames, params = decorator.args
  assert argnames == "_env_matrix_setup"
  controller, tracker = params
  assert controller.id == "scene-controller" and tracker.id == "cpp-tracker"
  assert controller.values[0].profile is FULL_STACK
  assert tracker.values[0].profile is FULL_STACK_TRACKER
  assert not controller.marks
  assert [mark.name for mark in tracker.marks] == ["xfail"]


def test_pixel_box_round_trip_is_exact_inverse():
  normalized = {"x": 0.56, "y": 0.1, "width": 0.24, "height": 0.49}
  pixels = normalized_to_pixel_box(normalized)
  assert pixels["width"] == pytest.approx(0.24 * 571.2592026968458)
  back = pixel_to_normalized_box(pixels)
  assert back == pytest.approx(normalized)


def test_to_pixel_boxes_replaces_normalized_box_without_mutating_input():
  payload = {"id": "camera1", "rate": 9.8, "objects": {"person": [
    {"id": 1, "category": "person",
     "bounding_box": {"x": 0.56, "y": 0.0, "width": 0.24, "height": 0.49}}]}}
  converted = to_pixel_boxes(payload)
  detection = converted["objects"]["person"][0]
  assert "bounding_box" not in detection
  assert detection["bounding_box_px"]["y"] == pytest.approx(240.0)
  assert "bounding_box" in payload["objects"]["person"][0]


def test_set_box_y_and_height_work_on_either_box_form():
  normalized = {"bounding_box": {"x": 0.5, "y": 0.0, "width": 0.2, "height": 0.4}}
  pixels = {"bounding_box_px": normalized_to_pixel_box(normalized["bounding_box"])}
  for detection in (normalized, pixels):
    set_box_y(detection, 0.25)
    assert box_height(detection) == pytest.approx(0.4)
  assert normalized["bounding_box"]["y"] == 0.25
  assert pixel_to_normalized_box(pixels["bounding_box_px"])["y"] == pytest.approx(0.25)
