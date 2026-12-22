# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests of the replay driver helpers that run without Docker or RobotVisionTests."""

import json
from pathlib import Path

import pytest

from replay.run_replay import parity_variant, resolve_split_timestamps


@pytest.fixture(name="observations")
def fixture_observations(tmp_path):
  path = tmp_path / "observation-data.jsonl"
  lines = [{"camera_id": camera, "timestamp": stamp}
           for stamp in ("2026-11-17T15:21:09.242Z", "2026-11-17T15:21:09.339Z") for camera in ("a", "b")]
  path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
  return path


def test_resolves_first_and_equivalent_timestamps(observations):
  resolved = resolve_split_timestamps(["2026-11-17T15:21:09.339000+00:00", "first", "first"], observations)

  assert resolved == ["2026-11-17T15:21:09.242Z", "2026-11-17T15:21:09.339Z"]


def test_rejects_a_timestamp_without_frame(observations):
  with pytest.raises(ValueError, match="no frame"):
    resolve_split_timestamps(["2026-11-17T15:21:10Z"], observations)


def test_nothing_to_split(observations):
  assert resolve_split_timestamps([], observations) == []


def test_parity_is_checked_on_the_baseline_variant():
  variants = [Path("run") / name for name in ("q0_1", "baseline", "r_x4")]

  assert parity_variant(variants) == Path("run") / "baseline"
  assert parity_variant(variants[::2]) == Path("run") / "q0_1"
