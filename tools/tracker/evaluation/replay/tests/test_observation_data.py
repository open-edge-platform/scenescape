# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests of the canonical observation-data conversion and its schema."""

import json
from pathlib import Path

import jsonschema
import pytest

from replay.client import observation_data

SCHEMA_PATH = (Path(__file__).resolve().parents[5] / "tracker" / "schema"
               / "observation-data.schema.json")
NOISE = [0.1 if row == col else 0.0 for row in range(7) for col in range(7)]
FRUSTUM_COVARIANCE = [0.5 if row == col else 0.0 for row in range(3) for col in range(3)]


def _response(*entries, mode="CONDITIONING_MODE_FULL"):
  return {"mode": mode, "measurements": list(entries)}


def _ok_entry(detection_id="0"):
  # MessageToDict omits proto3 defaults: here ray_origin.z, z_measured and edge_valid_mask.
  return {
    "detection_id": detection_id,
    "status": "MEASUREMENT_STATUS_OK",
    "depth_source": "DEPTH_SOURCE_FRUSTUM",
    "measurement": {"mean": [1, 2, 0.9, 0.5, 0.4, 1.8, 0], "noise_covariance": NOISE,
                    "has_orientation": True},
    "frustum": {"ray_origin": {"x": 1.0, "y": -2.0}, "ray": {"x": 0.6, "y": 0.8, "z": 0.0},
                "mean": {"x": 1.0, "y": 2.0, "z": 0.9}, "covariance": FRUSTUM_COVARIANCE,
                "depth_est": 5.0, "depth_sigma": 0.7, "depth_lo": 3.0, "depth_hi": 8.0, "score": 0.9},
    "amodal": {"depth": 5.2, "depth_variance": 0.3},
  }


@pytest.fixture(name="validator", scope="module")
def fixture_validator():
  schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
  jsonschema.Draft202012Validator.check_schema(schema)
  return jsonschema.Draft202012Validator(schema)


def test_converts_an_ok_measurement():
  entry = observation_data.detection_measurement(_ok_entry(), "person")

  assert entry["status"] == "ok"
  assert entry["depth_source"] == "frustum"
  assert entry["measurement"]["noise_covariance"][2][2] == 0.1
  assert entry["measurement"]["noise_covariance"][2][3] == 0.0
  assert entry["measurement"]["z_measured"] is False
  assert entry["frustum"]["ray_origin"] == [1.0, -2.0, 0.0]
  assert entry["frustum"]["edge_valid_mask"] == 0
  assert entry["amodal"] == {"depth": 5.2, "depth_variance": 0.3}


def test_unobservable_depth_has_no_measurement():
  entry = observation_data.detection_measurement(
    {"detection_id": "1", "status": "MEASUREMENT_STATUS_DEPTH_UNOBSERVABLE"}, "person")

  assert entry == {"detection_id": "1", "category": "person", "status": "depth_unobservable"}


@pytest.mark.parametrize("entry, message", [
  ({"status": "MEASUREMENT_STATUS_UNSPECIFIED"}, "unexpected status"),
  ({**_ok_entry(), "depth_source": "SOMETHING"}, "unexpected depth_source"),
  ({**_ok_entry(), "measurement": {"mean": [0] * 6, "noise_covariance": NOISE}}, "7 values"),
  ({**_ok_entry(), "measurement": {"mean": [0] * 7, "noise_covariance": [0] * 48}}, "49 values"),
])
def test_rejects_malformed_entries(entry, message):
  with pytest.raises(ValueError, match=message):
    observation_data.detection_measurement(entry, "person")


def test_response_needs_one_measurement_per_detection():
  with pytest.raises(ValueError, match="1 measurements for 2 detections"):
    observation_data.response_measurements(_response(_ok_entry()), "person", 2)


def test_response_mode():
  assert observation_data.response_mode(_response()) == "full"
  assert observation_data.response_mode(_response(mode="CONDITIONING_MODE_FRUSTUM_ONLY")) == "frustum_only"
  with pytest.raises(ValueError, match="auto"):
    observation_data.response_mode(_response(mode="CONDITIONING_MODE_AUTO"))


def test_frame_boxes_index_detections_and_skip_boxless_ones():
  frame = {"objects": {"person": [
    {"bounding_box_px": {"x": 1, "y": 2, "width": 3, "height": 4}},
    {"translation": [0, 0, 0]},
    {"bounding_box_px": {"x": 5, "y": 6, "width": 7, "height": 8}},
  ]}}

  boxes = observation_data.frame_boxes(frame)

  assert [detection_id for detection_id, _ in boxes["person"]] == ["0", "2"]
  assert boxes["person"][1][1] == {"x": 5.0, "y": 6.0, "width": 7.0, "height": 8.0}


def test_converted_frame_matches_the_schema(validator):
  response = _response(_ok_entry("0"), {"detection_id": "1",
                                        "status": "MEASUREMENT_STATUS_DEPTH_UNOBSERVABLE"})
  frame = observation_data.observation_frame(
    "scene", "camera1", "2026-11-17T15:21:09.242Z", observation_data.response_mode(response),
    observation_data.response_measurements(response, "person", 2))

  validator.validate(json.loads(json.dumps(frame)))


def test_schema_examples_are_valid(validator):
  for example in validator.schema["examples"]:
    validator.validate(example)


def test_schema_requires_the_measurement_of_ok_entries(validator):
  frame = observation_data.observation_frame("scene", "camera1", "2026-11-17T15:21:09.242Z", "full",
                                             [observation_data.detection_measurement(_ok_entry(), "person")])
  del frame["measurements"][0]["measurement"]

  assert not validator.is_valid(frame)
