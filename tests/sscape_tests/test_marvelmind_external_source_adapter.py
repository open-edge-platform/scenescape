#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for Marvelmind → external_source adapter pure helpers."""

import importlib.util
import json
import math
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from scene_common.schema import SchemaValidation

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ADAPTER_PATH = (
  _REPO_ROOT / "tools" / "external_source_adapters" / "marvelmind_to_external_source.py"
)
_SCHEMA_PATH = _REPO_ROOT / "controller" / "src" / "schema" / "metadata.schema.json"
_SPEC = importlib.util.spec_from_file_location(
  "marvelmind_to_external_source", _ADAPTER_PATH)
_ADAPTER = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _ADAPTER
_SPEC.loader.exec_module(_ADAPTER)

IDENTITY_QUAT = _ADAPTER.IDENTITY_QUAT
HedgeSample = _ADAPTER.HedgeSample
MarvelmindBridge = _ADAPTER.MarvelmindBridge
build_payload = _ADAPTER.build_payload
parse_location = _ADAPTER.parse_location
parse_scene_transform = _ADAPTER.parse_scene_transform
yaw_deg_to_quaternion = _ADAPTER.yaw_deg_to_quaternion

IDENTITY_TRANSFORM = ([0.0, 0.0, 0.0], list(IDENTITY_QUAT))


@pytest.fixture(scope="module")
def schema():
  return SchemaValidation(str(_SCHEMA_PATH), is_multi_message=True)


def _raw(payload):
  return json.dumps(payload).encode("utf-8")


def _bridge(**kwargs):
  defaults = {
    "output": MagicMock(), "output_topic": "scenescape/external/mm-1/person",
    "input_topic": "marvelmind/#", "source_id": "mm-1", "category": "person",
    "scene_transform": IDENTITY_TRANSFORM, "object_size": [0.5, 0.5, 0.5]}
  defaults.update(kwargs)
  return MarvelmindBridge(**defaults)


def test_parse_location_flat_metres_with_address_and_quality():
  sample = parse_location(
    "marvelmind/hedge", _raw({"address": 16, "x": 1.5, "y": -2.25, "z": 0.8, "quality": 92}))
  assert sample == HedgeSample("16", [1.5, -2.25, 0.8], 92.0)


def test_parse_location_takes_address_from_topic_and_defaults_z():
  sample = parse_location("marvelmind/16/location", _raw({"X": 1.0, "Y": 2.0}))
  assert sample.address == "16"
  assert sample.position == [1.0, 2.0, 0.0]
  assert sample.quality is None


def test_parse_location_scales_millimetre_fields():
  sample = parse_location(
    "marvelmind/16", _raw({"x_mm": 1500, "y_mm": -250, "z_mm": 1000}))
  assert sample.position == pytest.approx([1.5, -0.25, 1.0])


def test_parse_location_reads_nested_location_object():
  sample = parse_location(
    "marvelmind/telemetry", _raw({"addr": "7", "location": {"x_m": 3.0, "y_m": 4.0}}))
  assert sample.address == "7"
  assert sample.position == [3.0, 4.0, 0.0]


def test_parse_location_applies_plain_scale_only_to_unsuffixed_fields():
  sample = parse_location(
    "marvelmind/16", _raw({"x": 1500, "y": 250, "z_m": 1.2}), plain_scale=0.001)
  assert sample.position == pytest.approx([1.5, 0.25, 1.2])


@pytest.mark.parametrize("topic, raw", [
  ("marvelmind/16", b"not json"),
  ("marvelmind/16", b"\xff\xfe"),
  ("marvelmind/16", _raw([1.0, 2.0, 3.0])),
  ("marvelmind/16", _raw({"x": 1.0})),
  ("marvelmind/16", _raw({"x": True, "y": 2.0})),
  ("marvelmind/16", _raw({"x": "1.0", "y": 2.0})),
  ("marvelmind/16", b'{"x": NaN, "y": 2.0}'),
  ("marvelmind/hedge", _raw({"x": 1.0, "y": 2.0})),
  ("marvelmind/16", _raw({"battery_v": 3.8})),
])
def test_parse_location_rejects_non_location_messages(topic, raw):
  assert parse_location(topic, raw) is None


def test_yaw_deg_to_quaternion():
  assert yaw_deg_to_quaternion(0.0) == pytest.approx(IDENTITY_QUAT)
  quat = yaw_deg_to_quaternion(90.0)
  assert quat == pytest.approx([0.0, 0.0, math.sqrt(0.5), math.sqrt(0.5)])


def test_parse_scene_transform_identity_and_values():
  assert parse_scene_transform("") == IDENTITY_TRANSFORM
  translation, rotation = parse_scene_transform("2.0, 3.5, 0, 180")
  assert translation == [2.0, 3.5, 0.0]
  assert rotation == pytest.approx([0.0, 0.0, 1.0, 0.0], abs=1e-9)


@pytest.mark.parametrize("raw", ["1,2,3", "1,2,3,4,5", "a,b,c,d", "1,2,inf,0"])
def test_parse_scene_transform_rejects_invalid_input(raw):
  with pytest.raises(SystemExit):
    parse_scene_transform(raw)


def test_build_payload_is_valid_scene_frame_untracked_message(schema):
  payload = build_payload(
    HedgeSample("16", [1.0, 2.0, 0.8], 87.0), "mm-1", "person",
    parse_scene_transform("2,3,0,90"), [0.5, 0.5, 0.5])

  assert schema.validateMessage("external_source", payload, True)
  assert payload["source_id"] == "mm-1"
  assert payload["track"] is False
  assert payload["pose"]["reference_frame"] == "scene"
  assert payload["pose"]["translation"] == [2.0, 3.0, 0.0]
  assert payload["objects"] == [{
    "id": "mm-1-16",
    "category": "person",
    "translation": [1.0, 2.0, 0.8],
    "size": [0.5, 0.5, 0.5],
    "confidence": pytest.approx(0.87),
  }]


@pytest.mark.parametrize("quality", [None, 0.0])
def test_build_payload_omits_confidence_without_positive_quality(schema, quality):
  payload = build_payload(
    HedgeSample("16", [1.0, 2.0, 0.8], quality), "mm-1", "person",
    IDENTITY_TRANSFORM, [0.5, 0.5, 0.5], fixed_z=0.0)

  assert schema.validateMessage("external_source", payload, True)
  assert "confidence" not in payload["objects"][0]
  assert payload["objects"][0]["translation"] == [1.0, 2.0, 0.0]


def test_build_payload_caps_confidence_at_one():
  payload = build_payload(
    HedgeSample("16", [0.0, 0.0, 0.0], 150.0), "mm-1", "person",
    IDENTITY_TRANSFORM, [0.5, 0.5, 0.5])
  assert payload["objects"][0]["confidence"] == 1.0


def test_bridge_publishes_location_to_output_topic():
  bridge = _bridge()
  bridge.handle_message(None, None, SimpleNamespace(
    topic="marvelmind/16", payload=_raw({"x": 1.0, "y": 2.0, "z": 0.5})))

  bridge.output.publish.assert_called_once()
  topic, body = bridge.output.publish.call_args.args
  assert topic == "scenescape/external/mm-1/person"
  assert json.loads(body)["objects"][0]["id"] == "mm-1-16"


@pytest.mark.parametrize("kwargs, payload", [
  ({"addresses": ["7"]}, {"address": 16, "x": 1.0, "y": 2.0}),
  ({"min_quality": 50.0}, {"address": 16, "x": 1.0, "y": 2.0, "quality": 10}),
  ({}, {"battery_v": 3.8}),
])
def test_bridge_skips_filtered_or_unparsed_messages(kwargs, payload):
  bridge = _bridge(**kwargs)
  bridge.handle_message(None, None, SimpleNamespace(topic="marvelmind/16", payload=_raw(payload)))
  bridge.output.publish.assert_not_called()


def test_bridge_subscribes_only_after_successful_connect():
  bridge = _bridge()
  client = MagicMock()
  bridge.on_input_connect(client, None, {}, 5)
  client.subscribe.assert_not_called()
  bridge.on_input_connect(client, None, {}, 0)
  client.subscribe.assert_called_once_with("marvelmind/#")
