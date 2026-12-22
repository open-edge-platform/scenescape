# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Parity of an observation replay with the black-box run of the same pipeline config.

Usage (from tools/tracker/evaluation):
  python -m replay.compare_runs REPLAY_DIR BLACK_BOX_RUN_DIR [--skip S] [--max-rms M]
                                [--accuracy-tolerance F] [--xy-only | --z-only]

REPLAY_DIR is a replay recording (scenarios/ReplayScenarioTest.ReplaysObservations/<variant>),
BLACK_BOX_RUN_DIR the pipeline run directory of the black-box run. Replay tracks are paired with
black-box tracks (utils.tracks.match_tracks) on the dataset timestamps both publish, and their
position difference is reported after the first --skip seconds, with the accuracy of each against
the ground truth (visualization.compare_scenarios.scenario_metrics) and the known sources of
divergence: observation processor calls the live tracker failed (it used its local projection),
measurements the replay dropped, and the live chunks that differ from the replay's one track() call
per timestamp. The live scheduler chunks by arrival (wall clock): a split chunk holds only some
cameras of a timestamp, whose other cameras follow in the next chunk; a merged timestamp shares a
chunk with the next one, so it was never published. Since the replay cannot know the live chunks,
parity is approximate: both runs have the same number of tracks, all paired, each accuracy metric of
the replay is within --accuracy-tolerance of the black box's (at least ACCURACY_FLOOR_M), and the
difference RMS is within --max-rms; the exit code is 1 otherwise. See the Replay tool section of
.github/plans/plan-observation-replay.md.
"""

import argparse
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# pylint: disable=wrong-import-position
from utils.tracks import add_space_arguments, match_tracks, position_distance  # noqa: E402
from visualization.compare_scenarios import scenario_metrics  # noqa: E402
from visualization.scenario_data import (  # noqa: E402
  DETECTIONS_FILE,
  PIPELINE_RUN_FILES,
  TRACKS_FILE,
  Scenario,
  load_scenario,
)
# pylint: enable=wrong-import-position

DEFAULT_SKIP_S = 1.5    # [s] track initialization, where the runs may legitimately differ
DEFAULT_MAX_RMS_M = 0.2
DEFAULT_ACCURACY_TOLERANCE = 0.1  # relative to the black box's metric
ACCURACY_FLOOR_M = 0.05           # smallest accepted accuracy difference
ACCURACY_METRICS = ("horizontal_rms", "horizontal_max", "vertical_rms", "vertical_max")
OBSERVATION_DATA_FILE = "observation-data.jsonl"
TRACKER_LOG = "harness/tracker_logs.txt"
FAILED_CALL = "Observation processor call failed"
DISPATCHED = re.compile(r"TimeChunkScheduler stopped \(dispatched=(\d+)")


def _positions(scenario: Scenario) -> Dict[str, Dict[int, Tuple[float, ...]]]:
  """{track_id: {epoch milliseconds: (x, y, z)}}: both runs publish at dataset timestamps."""
  start = scenario.start.timestamp() if scenario.start is not None else 0.0
  result: Dict[str, Dict[int, Tuple[float, ...]]] = {}
  for row in scenario.tracks.itertuples():
    point = (row.x, row.y) if math.isnan(row.z) else (row.x, row.y, row.z)
    result.setdefault(str(row.track_id), {})[round((start + row.t) * 1000.0)] = point
  return result


def _ground_truth_start_ms(*scenarios: Scenario) -> Optional[int]:
  starts = [round((scenario.start.timestamp() + scenario.ground_truth["t"].min()) * 1000.0)
            for scenario in scenarios
            if scenario.start is not None and not scenario.ground_truth.empty]
  return min(starts) if starts else None


def _count_lines(path: Path, predicate) -> int:
  if not path.is_file():
    return 0
  with open(path, encoding="utf-8", errors="replace") as stream:
    return sum(1 for line in stream if predicate(line))


def _dropped_measurements(path: Path) -> int:
  if not path.is_file():
    return 0
  dropped = 0
  with open(path, encoding="utf-8") as stream:
    for line in stream:
      if line.strip():
        dropped += sum(1 for entry in json.loads(line).get("measurements", [])
                       if entry.get("status") != "ok")
  return dropped


def _timestamps(path: Path) -> set:
  """Distinct timestamps of a JSONL file."""
  if not path.is_file():
    return set()
  with open(path, encoding="utf-8") as stream:
    return {json.loads(line).get("timestamp") for line in stream if line.strip()}


def _dispatched_chunks(log: Path) -> Optional[int]:
  """Chunks the live Tracker Service dispatched, from its scheduler's stop message."""
  if not log.is_file():
    return None
  match = DISPATCHED.search(log.read_text(encoding="utf-8", errors="replace"))
  return int(match.group(1)) if match else None


def divergence_sources(replay_dir: Path, black_box_dir: Path) -> Dict[str, Optional[int]]:
  """Counts of the known reasons why a replay can differ from the live run.

  The harness merges outputs of one timestamp (harness/outputs.jsonl), so split chunks are the
  dispatched chunks beyond the published timestamps; None when the log has no scheduler summary.
  """
  log = black_box_dir / TRACKER_LOG
  published = len(_timestamps(black_box_dir / PIPELINE_RUN_FILES[TRACKS_FILE]))
  inputs = len(_timestamps(black_box_dir / PIPELINE_RUN_FILES[DETECTIONS_FILE]))
  dispatched = _dispatched_chunks(log)
  return {
    "observation_processor_failures": _count_lines(log, lambda line: FAILED_CALL in line),
    "dropped_measurements": _dropped_measurements(replay_dir / OBSERVATION_DATA_FILE),
    "split_chunks": None if dispatched is None else max(dispatched - published, 0),
    "merged_timestamps": max(inputs - published, 0),
  }


def _differences(replay_positions, black_box_positions, pairs, skip_from_ms, space):
  """(epoch ms, distance) of every paired track at the timestamps both publish after the skip."""
  differences: List[Tuple[int, float]] = []
  for replay_id, black_box_id in pairs:
    replay_track = replay_positions[replay_id]
    black_box_track = black_box_positions[black_box_id]
    for key in sorted(set(replay_track) & set(black_box_track)):
      if skip_from_ms is None or key >= skip_from_ms:
        differences.append((key, position_distance(replay_track[key], black_box_track[key], space)))
  return differences


def _first_published_s(positions, origin_ms: Optional[int]) -> Optional[float]:
  keys = [key for track in positions.values() for key in track]
  if not keys or origin_ms is None:
    return None
  return (min(keys) - origin_ms) / 1000.0


def accuracy_within(replay: Dict[str, float], black_box: Dict[str, float],
                    tolerance: float = DEFAULT_ACCURACY_TOLERANCE) -> Dict[str, bool]:
  """Per accuracy metric: replay within tolerance x black box (at least ACCURACY_FLOOR_M); NaN in both is equal."""
  result = {}
  for metric in ACCURACY_METRICS:
    first, second = replay.get(metric, math.nan), black_box.get(metric, math.nan)
    if math.isnan(first) or math.isnan(second):
      result[metric] = math.isnan(first) and math.isnan(second)
    else:
      result[metric] = abs(first - second) <= max(tolerance * abs(second), ACCURACY_FLOOR_M)
  return result


def compare_runs(replay_dir, black_box_dir, skip_s: float = DEFAULT_SKIP_S,
                 max_rms_m: float = DEFAULT_MAX_RMS_M,
                 accuracy_tolerance: float = DEFAULT_ACCURACY_TOLERANCE,
                 space: str = "xyz") -> Dict[str, Any]:
  """Parity report of a replay recording against a black-box run directory."""
  replay_dir = Path(replay_dir)
  black_box_dir = Path(black_box_dir)
  replay = load_scenario(replay_dir)
  black_box = load_scenario(black_box_dir)
  replay_positions = _positions(replay)
  black_box_positions = _positions(black_box)
  pairs = match_tracks(replay_positions, black_box_positions, space)
  origin_ms = _ground_truth_start_ms(replay, black_box)
  skip_from_ms = None if origin_ms is None else origin_ms + round(skip_s * 1000.0)
  differences = _differences(replay_positions, black_box_positions, pairs, skip_from_ms, space)
  distances = np.array([distance for _, distance in differences])
  rms = float(np.sqrt(np.mean(np.square(distances)))) if len(distances) else math.nan
  maximum = float(distances.max()) if len(distances) else math.nan
  max_at = (differences[int(distances.argmax())][0] - origin_ms) / 1000.0 \
    if len(distances) and origin_ms is not None else None
  same_tracks = len(replay_positions) == len(black_box_positions) == len(pairs) > 0
  accuracy = {"replay": scenario_metrics(replay_dir, warm_up=skip_s, space=space),
              "black_box": scenario_metrics(black_box_dir, warm_up=skip_s, space=space)}
  within = accuracy_within(accuracy["replay"], accuracy["black_box"], accuracy_tolerance)
  return {
    "replay": str(replay_dir),
    "black_box": str(black_box_dir),
    "skip_s": skip_s,
    "tracks": {"replay": len(replay_positions), "black_box": len(black_box_positions), "paired": len(pairs)},
    "pairs": pairs,
    "first_published_s": {"replay": _first_published_s(replay_positions, origin_ms),
                          "black_box": _first_published_s(black_box_positions, origin_ms)},
    "common_frames": len(differences),
    "difference_rms_m": rms,
    "difference_max_m": maximum,
    "difference_max_at_s": max_at,
    "accuracy": accuracy,
    "accuracy_within": within,
    "divergence": divergence_sources(replay_dir, black_box_dir),
    "thresholds": {"max_rms_m": max_rms_m, "accuracy_tolerance": accuracy_tolerance},
    "parity": bool(same_tracks and len(differences) > 0 and rms <= max_rms_m and all(within.values())),
  }


def _value(value) -> str:
  if value is None or (isinstance(value, float) and math.isnan(value)):
    return "-"
  return f"{value:.3f}" if isinstance(value, float) else str(value)


def format_report(report: Dict[str, Any]) -> str:
  """Human-readable parity report."""
  tracks = report["tracks"]
  lines = [
    f"Parity: {'PASS' if report['parity'] else 'FAIL'}  (replay {report['replay']} vs black box "
    f"{report['black_box']})",
    f"  tracks: replay {tracks['replay']}, black box {tracks['black_box']}, paired {tracks['paired']}",
    f"  first published [s]: replay {_value(report['first_published_s']['replay'])}, "
    f"black box {_value(report['first_published_s']['black_box'])}",
    f"  difference after {report['skip_s']:g} s over {report['common_frames']} frames: "
    f"rms {_value(report['difference_rms_m'])} m (max {report['thresholds']['max_rms_m']:g}), "
    f"max {_value(report['difference_max_m'])} m at {_value(report['difference_max_at_s'])} s",
    f"  accuracy vs ground truth [m]:    replay   black box   (within "
    f"{report['thresholds']['accuracy_tolerance']:.0%}, at least {ACCURACY_FLOOR_M:g} m)",
  ]
  for metric in ACCURACY_METRICS:
    lines.append(f"    {metric:<28} {_value(report['accuracy']['replay'].get(metric)):>8}  "
                 f"{_value(report['accuracy']['black_box'].get(metric)):>9}   "
                 f"{'ok' if report['accuracy_within'][metric] else 'OUT'}")
  divergence = report["divergence"]
  lines.append(
    f"  divergence sources: {divergence['observation_processor_failures']} failed observation processor "
    f"calls (live), {divergence['dropped_measurements']} dropped measurements (replay), "
    f"{_value(divergence['split_chunks'])} split chunks and {divergence['merged_timestamps']} merged "
    f"timestamps (live chunking)")
  return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
  parser = argparse.ArgumentParser(description=__doc__.split("\n\n", maxsplit=1)[0])
  parser.add_argument("replay", type=Path, help="replay recording directory")
  parser.add_argument("black_box", type=Path, help="black-box pipeline run directory")
  parser.add_argument("--skip", type=float, default=DEFAULT_SKIP_S, help="seconds to skip at the start")
  parser.add_argument("--max-rms", type=float, default=DEFAULT_MAX_RMS_M,
                      help=f"limit of the difference RMS [m] (default {DEFAULT_MAX_RMS_M})")
  parser.add_argument("--accuracy-tolerance", type=float, default=DEFAULT_ACCURACY_TOLERANCE,
                      help="relative limit of each accuracy metric's difference "
                           f"(default {DEFAULT_ACCURACY_TOLERANCE})")
  add_space_arguments(parser)
  args = parser.parse_args(argv)
  report = compare_runs(args.replay, args.black_box, args.skip, args.max_rms, args.accuracy_tolerance,
                        args.space)
  print(format_report(report))
  return 0 if report["parity"] else 1


if __name__ == "__main__":
  sys.exit(main())
