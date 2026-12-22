# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests of replay_config.json generation."""

import pytest

from replay.replay_config import build_replay_config, sweep_variants

TRACKER_CONFIG = {
  "scenes": [],
  "tracking": {
    "time_chunking_rate_fps": 15,
    "max_unreliable_time_s": 1.0,
    "association": {"metric": "position_mahalanobis", "threshold": 0.99},
    "filter": {"process_noise": 1.0e-4, "measurement_noise": 0.2},
    "time_chunking_enabled": True,
  },
}


def test_baseline_keeps_the_tracking_keys_the_replay_applies():
  config = build_replay_config(TRACKER_CONFIG, "person")

  assert config["category"] == "person"
  assert config["footprint_z"] is True
  assert config["split_timestamps"] == [] and config["camera_order"] == []
  [variant] = config["variants"]
  assert variant["name"] == "baseline"
  assert variant["measurement_noise_scale"] == 1.0
  assert variant["tracking"] == {key: value for key, value in TRACKER_CONFIG["tracking"].items()
                                 if key != "time_chunking_enabled"}


def test_variants_override_the_tracking_block():
  config = build_replay_config(TRACKER_CONFIG, "person", [
    {"name": "baseline"},
    {"name": "q_x0_1", "tracking": {"filter": {"process_noise": 1.0e-5}}},
    {"name": "r_x4", "measurement_noise_scale": 4},
  ])

  baseline, low_q, high_r = config["variants"]
  assert low_q["tracking"]["filter"] == {"process_noise": 1.0e-5, "measurement_noise": 0.2}
  assert low_q["tracking"]["association"] == baseline["tracking"]["association"]
  assert high_r["measurement_noise_scale"] == 4.0
  assert TRACKER_CONFIG["tracking"]["filter"]["process_noise"] == 1.0e-4


@pytest.mark.parametrize("variants, message", [
  ([{"name": "../up"}], "must be letters"),
  ([{"name": "a", "extra": 1}], "unknown keys"),
  ([{"name": "a", "tracking": {"time_chunking_enabled": False}}], "unknown tracking keys"),
  ([{"name": "a", "measurement_noise_scale": 0}], "must be > 0"),
  ([{"name": "a", "tracking": {"filter": {"process_noise": "1e-5"}}}], "filter.process_noise must be a number"),
  ([{"name": "a", "tracking": {"max_unreliable_time_s": True}}], "must be a number"),
  ([{"name": "a"}, {"name": "a"}], "unique"),
  (["a"], "mapping"),
])
def test_rejects_invalid_variants(variants, message):
  with pytest.raises(ValueError, match=message):
    build_replay_config(TRACKER_CONFIG, "person", variants)


def test_sweep_variants_accepts_a_mapping_or_a_list():
  variants = [{"name": "baseline"}]

  assert sweep_variants({"variants": variants}) == variants
  assert sweep_variants(variants) == variants
  with pytest.raises(ValueError, match="non-empty"):
    sweep_variants({"variants": []})


def test_split_timestamps_and_camera_order_are_passed_through():
  config = build_replay_config(TRACKER_CONFIG, "person", split_timestamps=("2026-11-17T15:21:09.242Z",),
                               camera_order=("cam_b", "cam_a"))

  assert config["split_timestamps"] == ["2026-11-17T15:21:09.242Z"]
  assert config["camera_order"] == ["cam_b", "cam_a"]
