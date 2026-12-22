# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Accuracy of the variants of one observation replay run, around its single-camera intervals.

Usage (from tools/tracker/evaluation):
  python -m replay.summarize_variants RUN_DIR [--skip S] [--recovery-m M] [--csv FILE]

RUN_DIR is a replay run directory of run_replay.py (or the directory holding its variant
recordings). Per variant, with tracks paired to ground truth as in plot_scenario.py and errors
after the first --skip seconds:

  tracks                published tracks
  multi_rms_m           horizontal RMS error while several cameras measure the object
  single_peak_m         largest horizontal error inside the single-camera intervals, and its time
  single_peak_z_m       largest vertical error there
  recovery_s            time from the end of the last single-camera interval until the horizontal
                        error is below --recovery-m for good; NaN if it never is

Single-camera intervals come from the variant's observation-data.jsonl. Writes a CSV next to
the printed table (default RUN_DIR/variants.csv).
"""

import argparse
import math
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# pylint: disable=wrong-import-position
from replay.compare_runs import DEFAULT_SKIP_S  # noqa: E402
from visualization.plot_scenario import pair_tracks  # noqa: E402
from visualization.scenario_data import GROUND_TRUTH_FILE, align_track_to_truth, load_scenario  # noqa: E402
from visualization.uncertainty import object_observations, single_camera_intervals  # noqa: E402
# pylint: enable=wrong-import-position

REPLAY_TEST = "ReplayScenarioTest.ReplaysObservations"
DEFAULT_RECOVERY_M = 0.3
COLUMNS = ["variant", "tracks", "multi_rms_m", "single_peak_m", "single_peak_at_s", "single_peak_z_m",
           "recovery_s"]


def variant_directories(run_dir: Path) -> List[Path]:
  """Variant recordings below a run directory (scenarios/<test>/<variant>) or a test directory."""
  run_dir = Path(run_dir)
  for base in (run_dir / "scenarios" / REPLAY_TEST, run_dir):
    found = sorted(path.parent for path in base.glob(f"*/{GROUND_TRUTH_FILE}"))
    if found:
      return found
  return []


def _errors(scenario, skip_s: float) -> pd.DataFrame:
  """t, horizontal and vertical error, cameras measuring the object, of every paired track sample."""
  frames = []
  for track_id, object_id in pair_tracks(scenario).items():
    if object_id is None:
      continue
    aligned = align_track_to_truth(scenario, track_id, object_id).dropna(subset=["x_gt"])
    observations = object_observations(scenario, object_id)
    cameras = observations.groupby("t")["camera_id"].nunique()
    frames.append(pd.DataFrame({
      "t": aligned["t"],
      "horizontal": np.hypot(aligned["x"] - aligned["x_gt"], aligned["y"] - aligned["y_gt"]),
      "vertical": (aligned["z"] - aligned["z_gt"]).abs(),
      "cameras": aligned["t"].map(lambda t, counts=cameras: _cameras_at(counts, t)),
      "object_id": object_id,
    }))
  if not frames:
    return pd.DataFrame(columns=["t", "horizontal", "vertical", "cameras", "object_id"])
  errors = pd.concat(frames, ignore_index=True)
  start = scenario.ground_truth["t"].min() if not scenario.ground_truth.empty else 0.0
  return errors[errors["t"] >= start + skip_s].sort_values("t").reset_index(drop=True)


def _cameras_at(counts: pd.Series, t: float) -> int:
  if counts.empty:
    return 0
  index = int(np.argmin(np.abs(counts.index.to_numpy() - t)))
  return int(counts.iloc[index]) if abs(counts.index[index] - t) <= 1e-3 else 0


def _in_intervals(t: pd.Series, intervals) -> np.ndarray:
  inside = np.zeros(len(t), dtype=bool)
  for start, end in intervals:
    inside |= ((t >= start - 1e-6) & (t <= end + 1e-6)).to_numpy()
  return inside


def _recovery(errors: pd.DataFrame, end: float, threshold: float) -> float:
  after = errors[errors["t"] > end]
  if after.empty:
    return math.nan
  above = after[after["horizontal"] >= threshold]
  if above.empty:
    return float(after["t"].iloc[0] - end)
  recovered = after[after["t"] > above["t"].iloc[-1]]
  return float(recovered["t"].iloc[0] - end) if not recovered.empty else math.nan


def summarize(directory: Path, skip_s: float = DEFAULT_SKIP_S,
              recovery_m: float = DEFAULT_RECOVERY_M) -> Dict[str, object]:
  """Summary row of one variant recording."""
  scenario = load_scenario(directory)
  errors = _errors(scenario, skip_s)
  intervals = []
  for object_id in errors["object_id"].unique():
    intervals.extend(single_camera_intervals(object_observations(scenario, object_id)))
  single = errors[_in_intervals(errors["t"], intervals)]
  multi = errors[errors["cameras"] >= 2]
  peak = single.loc[single["horizontal"].idxmax()] if not single.empty else None
  return {
    "variant": directory.name,
    "tracks": int(scenario.tracks["track_id"].nunique()),
    "multi_rms_m": float(np.sqrt(np.mean(np.square(multi["horizontal"])))) if not multi.empty else math.nan,
    "single_peak_m": float(peak["horizontal"]) if peak is not None else math.nan,
    "single_peak_at_s": float(peak["t"]) if peak is not None else math.nan,
    "single_peak_z_m": float(single["vertical"].max()) if not single.empty else math.nan,
    "recovery_s": _recovery(errors, max(end for _, end in intervals), recovery_m) if intervals else math.nan,
  }


def summarize_run(run_dir: Path, skip_s: float = DEFAULT_SKIP_S,
                  recovery_m: float = DEFAULT_RECOVERY_M) -> pd.DataFrame:
  """One summary row per variant of a replay run.

  Raises:
    FileNotFoundError: If the run has no variant recordings.
  """
  directories = variant_directories(run_dir)
  if not directories:
    raise FileNotFoundError(f"No replay variant recordings in {run_dir}")
  return pd.DataFrame([summarize(directory, skip_s, recovery_m) for directory in directories],
                      columns=COLUMNS)


def main(argv: Optional[Sequence[str]] = None) -> int:
  parser = argparse.ArgumentParser(description=__doc__.split("\n\n", maxsplit=1)[0])
  parser.add_argument("run_dir", type=Path, help="replay run directory")
  parser.add_argument("--skip", type=float, default=DEFAULT_SKIP_S, help="seconds to skip at the start")
  parser.add_argument("--recovery-m", type=float, default=DEFAULT_RECOVERY_M,
                      help=f"horizontal error that ends the recovery [m] (default {DEFAULT_RECOVERY_M})")
  parser.add_argument("--csv", type=Path, help="CSV output (default RUN_DIR/variants.csv)")
  args = parser.parse_args(argv)
  try:
    table = summarize_run(args.run_dir, args.skip, args.recovery_m)
  except FileNotFoundError as error:
    parser.error(str(error))
  csv = args.csv or args.run_dir / "variants.csv"
  table.to_csv(csv, index=False)
  print(table.to_string(index=False, float_format=lambda value: f"{value:.3f}"))
  print(f"\nWritten: {csv}")
  return 0


if __name__ == "__main__":
  sys.exit(main())
