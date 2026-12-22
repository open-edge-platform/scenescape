# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests of the replay parity check against a black-box run."""

import json
import math
from datetime import datetime, timedelta, timezone

import pytest

from replay import compare_runs

START = datetime(2026, 11, 17, 15, 21, 9, tzinfo=timezone.utc)
FRAMES = 40  # 4 s at 10 fps


def _stamp(index):
  return (START + timedelta(milliseconds=100 * index)).isoformat(timespec="milliseconds").replace(
    "+00:00", "Z")


def _write_jsonl(path, lines):
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")


def _ground_truth():
  return [{"timestamp": _stamp(i), "objects": [{"id": 1, "category": "person",
                                                "translation": [0.1 * i, 0.0, 0.0]}]}
          for i in range(FRAMES)]


def _tracks(track_id, first, offset=lambda i: 0.0):
  return [{"timestamp": _stamp(i), "objects": [{"id": track_id, "category": "person",
                                                "translation": [0.1 * i + offset(i), 0.0, 0.0]}]}
          for i in range(first, FRAMES)]


@pytest.fixture(name="runs")
def fixture_runs(tmp_path):
  """(write, replay_dir, black_box_dir): write(replay_offset) creates both runs."""
  replay_dir = tmp_path / "replay"
  black_box_dir = tmp_path / "black_box"

  def write(replay_offset=lambda i: 0.01, observation_lines=()):
    _write_jsonl(replay_dir / "groundtruth.jsonl", _ground_truth())
    _write_jsonl(replay_dir / "tracks.jsonl", _tracks("replay-1", 3, replay_offset))
    _write_jsonl(replay_dir / "observation-data.jsonl", observation_lines)
    _write_jsonl(black_box_dir / "dataset" / "ground_truth.jsonl", _ground_truth())
    # Two cameras per timestamp; the last timestamp shared a chunk with the one before it.
    _write_jsonl(black_box_dir / "harness" / "inputs.jsonl",
                 [{"id": camera, "timestamp": _stamp(i)} for i in range(FRAMES)
                  for camera in ("cam1", "cam2")])
    # The live tracker publishes every chunk, also before the track is reliable.
    empty = [{"timestamp": _stamp(i), "objects": []} for i in range(2)]
    _write_jsonl(black_box_dir / "harness" / "outputs.jsonl", empty + _tracks("bb-1", 2)[:-1])
    (black_box_dir / "harness" / "tracker_logs.txt").write_text(
      "info\nwarning: Observation processor call failed: DEADLINE_EXCEEDED\n"
      f"info: TimeChunkScheduler stopped (dispatched={FRAMES + 2}, scope_limit_drops=0)\n",
      encoding="utf-8")
    return replay_dir, black_box_dir

  return write


def test_parity_holds_for_equal_runs(runs):
  replay_dir, black_box_dir = runs()

  report = compare_runs.compare_runs(replay_dir, black_box_dir, skip_s=1.0)

  assert report["parity"] is True
  assert report["tracks"] == {"replay": 1, "black_box": 1, "paired": 1}
  assert report["pairs"] == [("replay-1", "bb-1")]
  assert report["first_published_s"] == {"replay": 0.3, "black_box": 0.2}
  assert report["common_frames"] == FRAMES - 11
  assert report["difference_rms_m"] == pytest.approx(0.01)
  assert report["accuracy"]["replay"]["horizontal_rms"] == pytest.approx(0.01)
  assert report["accuracy"]["black_box"]["horizontal_rms"] == pytest.approx(0.0)
  assert "Parity: PASS" in compare_runs.format_report(report)


def test_reports_the_largest_difference(runs):
  replay_dir, black_box_dir = runs(replay_offset=lambda i: 0.5 if i == 25 else 0.0)

  report = compare_runs.compare_runs(replay_dir, black_box_dir, skip_s=1.0)

  assert report["parity"] is False
  assert report["difference_max_m"] == pytest.approx(0.5)
  assert report["difference_max_at_s"] == pytest.approx(2.5)
  assert "Parity: FAIL" in compare_runs.format_report(report)


def test_skip_excludes_the_initialization(runs):
  replay_dir, black_box_dir = runs(replay_offset=lambda i: 0.5 if i < 10 else 0.0)

  assert compare_runs.compare_runs(replay_dir, black_box_dir, skip_s=1.0)["parity"] is True
  assert compare_runs.compare_runs(replay_dir, black_box_dir, skip_s=0.0)["parity"] is False


def test_counts_divergence_sources(runs):
  ok = {"detection_id": "0", "category": "person", "status": "ok"}
  dropped = {"detection_id": "1", "category": "person", "status": "depth_unobservable"}
  replay_dir, black_box_dir = runs(observation_lines=[
    {"timestamp": _stamp(0), "camera_id": "cam1", "measurements": [ok, dropped]},
    {"timestamp": _stamp(0), "camera_id": "cam2", "measurements": [dropped]}])

  divergence = compare_runs.compare_runs(replay_dir, black_box_dir)["divergence"]

  # 39 published timestamps of 40, from 42 chunks.
  assert divergence == {"observation_processor_failures": 1, "dropped_measurements": 2,
                        "split_chunks": 3, "merged_timestamps": 1}


def test_split_chunks_are_unknown_without_the_scheduler_summary(runs):
  replay_dir, black_box_dir = runs()
  (black_box_dir / "harness" / "tracker_logs.txt").unlink()

  assert compare_runs.compare_runs(replay_dir, black_box_dir)["divergence"]["split_chunks"] is None


def test_cli_exit_code(runs, capsys):
  replay_dir, black_box_dir = runs()

  assert compare_runs.main([str(replay_dir), str(black_box_dir), "--skip", "1"]) == 0
  assert compare_runs.main([str(replay_dir), str(black_box_dir), "--max-rms", "0.001"]) == 1
  assert "divergence sources" in capsys.readouterr().out


@pytest.mark.parametrize("replay, black_box, within", [
  (0.85, 0.926, True),     # 8 % off
  (0.80, 0.926, False),    # 14 % off
  (0.04, 0.0, True),       # below the absolute floor
  (math.nan, math.nan, True),
  (0.1, math.nan, False),
])
def test_accuracy_within_tolerance(replay, black_box, within):
  metrics = {metric: 0.5 for metric in compare_runs.ACCURACY_METRICS}

  result = compare_runs.accuracy_within({**metrics, "horizontal_rms": replay},
                                        {**metrics, "horizontal_rms": black_box})

  assert result["horizontal_rms"] is within
  assert result["vertical_rms"] is True
