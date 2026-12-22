# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Summary of the prototype replays written by inject_measurements.py (experimental, in development).

Usage (from tools/tracker/evaluation):
  python -m replay.experimental.summarize_prototypes DIR [--skip S] [--height M]

Per variant directory of DIR, for a dataset with one object:

  bias, sigma     median along-ray measurement error and its sigma in the single-camera frames [m]
  z               mean and standard deviation of the normalised along-ray error there (0 and 1 if consistent)
  >3s             share of all measurements beyond 3 sigma along the ray
  tracks          published track ids of the reference case ("baseline", else the first)
  peak            largest horizontal track error in the single-camera frames [m]
  rms, max        horizontal track error over all frames [m]
  nees>           share of the filter steps with a position NEES above the chi-square(3) 97.5 % bound
  acf             lag-1 autocorrelation of the normalised along-ray innovation in the single-camera frames
  cases           range of ``peak`` over the Q/R cases, and how many of them published more than one track

Single-camera frames are the timestamps at which exactly one camera detects the object. Along-ray errors are
measurement minus ground-truth centre (footprint plus half of --height) on the ray through the box centre;
negative is toward the camera. Track errors are taken after the first --skip seconds, to the nearest track.
"""

import argparse
import json
import math
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Set, Tuple

import numpy as np

REPLAY_TEST = "ReplayScenarioTest.ReplaysObservations"
REFERENCE_CASE = "baseline"
CHI2_3_UPPER = 9.348
POSITION_STATES = ("x", "y", "z")
DEFAULT_SKIP_S = 1.5
DEFAULT_HEIGHT_M = 1.70


def _key(timestamp: str) -> int:
  """Milliseconds since the epoch of an ISO 8601 UTC timestamp."""
  return round(datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp() * 1000)


def _lines(path: Path) -> Iterator[Dict[str, Any]]:
  with open(path, encoding="utf-8") as stream:
    for line in stream:
      if line.strip():
        yield json.loads(line)


def load_truth(path: Path, height: float) -> Dict[int, np.ndarray]:
  """Centre of the (single) ground-truth object per timestamp."""
  return {_key(frame["timestamp"]): np.array(frame["objects"][0]["translation"]) + [0.0, 0.0, 0.5 * height]
          for frame in _lines(path) if frame["objects"]}


def load_measurements(path: Path) -> Tuple[List[Dict[str, Any]], Set[int]]:
  """The ok measurements (key, ray, mean, covariance) and the single-camera timestamps."""
  measurements = []
  detections: Dict[int, int] = {}
  for frame in _lines(path):
    key = _key(frame["timestamp"])
    detections[key] = detections.get(key, 0) + bool(frame["measurements"])
    for entry in frame["measurements"]:
      if entry["status"] == "ok":
        measurements.append({"key": key, "ray": np.array(entry["frustum"]["ray"]),
                             "mean": np.array(entry["measurement"]["mean"][:3]),
                             "covariance": np.array(entry["measurement"]["noise_covariance"])[:3, :3]})
  return measurements, {key for key, count in detections.items() if count == 1}


def measurement_stats(measurements: Sequence[Dict[str, Any]], truth: Dict[int, np.ndarray],
                      single: Set[int]) -> Dict[str, float]:
  """Along-ray bias, sigma and normalised error of the measurements."""
  rows = []
  for item in measurements:
    if item["key"] in truth:
      error = float((item["mean"] - truth[item["key"]]) @ item["ray"])
      sigma = math.sqrt(item["ray"] @ item["covariance"] @ item["ray"])
      rows.append((error, sigma, item["key"] in single))
  table = np.array(rows, dtype=float).reshape(-1, 3)
  alone = table[table[:, 2] > 0]
  if not len(alone):
    return {"bias": math.nan, "sigma": math.nan, "z_mean": math.nan, "z_std": math.nan, "beyond": math.nan}
  normalised = alone[:, 0] / alone[:, 1]
  return {"bias": float(np.median(alone[:, 0])), "sigma": float(np.median(alone[:, 1])),
          "z_mean": float(normalised.mean()), "z_std": float(normalised.std()),
          "beyond": float(np.mean(np.abs(table[:, 0] / table[:, 1]) > 3.0))}


def track_stats(case: Path, truth: Dict[int, np.ndarray], single: Set[int], start: int,
                height: float) -> Dict[str, float]:
  """Track ids and horizontal errors of one recorded case (tracks.jsonl holds footprint positions)."""
  ids: Set[str] = set()
  errors = []
  for frame in _lines(case / "tracks.jsonl"):
    key = _key(frame["timestamp"])
    ids.update(track["id"] for track in frame["objects"])
    if frame["objects"] and key in truth and key >= start:
      footprint = truth[key] - [0.0, 0.0, 0.5 * height]
      nearest = min(math.hypot(*(np.array(track["translation"][:2]) - footprint[:2])) for track in frame["objects"])
      errors.append((nearest, key in single))
  table = np.array(errors, dtype=float).reshape(-1, 2)
  alone = table[table[:, 1] > 0, 0]
  return {"tracks": len(ids), "peak": float(alone.max()) if len(alone) else math.nan,
          "rms": float(np.sqrt(np.mean(table[:, 0] ** 2))) if len(table) else math.nan,
          "max": float(table[:, 0].max()) if len(table) else math.nan}


def _innovation(step: Dict[str, Any], ray: np.ndarray) -> float:
  """Normalised along-ray innovation of a measured step."""
  innovation = (np.array(step["measurement"]["z"]) - np.array(step["z_pred"]))[:3]
  covariance = np.array(step["HPHt"])[:3, :3] + np.array(step["measurement"]["R"])[:3, :3]
  return float(innovation @ ray / math.sqrt(ray @ covariance @ ray))


def filter_stats(case: Path, truth: Dict[int, np.ndarray], rays: Dict[int, np.ndarray],
                 start: int) -> Dict[str, float]:
  """NEES share above its bound and the innovation autocorrelation of one recorded case.

  ``rays``: ray of the measuring camera at each single-camera timestamp.
  """
  states: Optional[List[int]] = None
  nees, innovations = [], []
  for step in _lines(case / "estimator.jsonl"):
    if step["type"] == "config":
      states = [step["state_names"].index(name) for name in POSITION_STATES]
      continue
    key = _key(step["timestamp"])
    if states is None or "measured" not in step or key not in truth or key < start:
      continue
    error = np.array(step["x"])[states] - truth[key]
    nees.append(float(error @ np.linalg.solve(np.array(step["P"])[np.ix_(states, states)], error)))
    if step["measured"] and key in rays and step["measurement"].get("R") is not None:
      innovations.append(_innovation(step, rays[key]))
  correlation = math.nan
  if len(innovations) > 2:
    correlation = float(np.corrcoef(innovations[:-1], innovations[1:])[0, 1])
  return {"nees_above": float(np.mean(np.array(nees) > CHI2_3_UPPER)) if nees else math.nan, "acf": correlation}


def summarize(directory: Path, skip_s: float, height: float) -> Optional[Dict[str, Any]]:
  """Summary row of one variant directory, or None when it holds no recording."""
  replay_input = directory / "replay_input"
  cases = sorted(path.parent for path in (directory / "scenarios" / REPLAY_TEST).glob("*/tracks.jsonl"))
  if not cases or not (replay_input / "observation-data.jsonl").is_file():
    return None
  truth = load_truth(replay_input / "groundtruth.jsonl", height)
  measurements, single = load_measurements(replay_input / "observation-data.jsonl")
  rays = {item["key"]: item["ray"] for item in measurements if item["key"] in single}
  start = min(truth) + round(skip_s * 1000)
  reference = next((case for case in cases if case.name == REFERENCE_CASE), cases[0])
  per_case = [track_stats(case, truth, single, start, height) for case in cases]
  peaks = [stats["peak"] for stats in per_case]
  return {"variant": directory.name, **measurement_stats(measurements, truth, single),
          **track_stats(reference, truth, single, start, height), **filter_stats(reference, truth, rays, start),
          "cases": len(cases), "peak_min": min(peaks), "peak_max": max(peaks),
          "split": sum(stats["tracks"] > 1 for stats in per_case)}


def format_row(row: Dict[str, Any]) -> str:
  """One line of the printed table."""
  return (f"{row['variant']:22s} {row['bias']:+6.2f} {row['sigma']:5.2f}  {row['z_mean']:+5.2f}/{row['z_std']:4.2f} "
          f"{100 * row['beyond']:5.1f}%  {row['tracks']:6d} {row['peak']:5.2f}  {row['rms']:4.2f} {row['max']:5.2f} "
          f"{100 * row['nees_above']:5.0f}% {row['acf']:+5.2f}  {row['peak_min']:.2f}..{row['peak_max']:.2f} "
          f"({row['split']} of {row['cases']} split)")


HEADER = (f"{'variant':22s} {'bias':>6s} {'sigma':>5s}  {'z mean/std':>10s} {'>3s':>6s}  {'tracks':>6s} {'peak':>5s}  "
          f"{'rms':>4s} {'max':>5s} {'nees>':>6s} {'acf':>5s}  cases: peak range")


def main(argv: Optional[Sequence[str]] = None) -> int:
  parser = argparse.ArgumentParser(description=__doc__.split("\n\n", maxsplit=1)[0])
  parser.add_argument("directory", type=Path, help="output directory of inject_measurements.py")
  parser.add_argument("--skip", type=float, default=DEFAULT_SKIP_S, help="seconds of track errors to skip at the start")
  parser.add_argument("--height", type=float, default=DEFAULT_HEIGHT_M, help="true object height [m]")
  args = parser.parse_args(argv)
  rows = [summarize(path, args.skip, args.height) for path in sorted(args.directory.iterdir()) if path.is_dir()]
  rows = [row for row in rows if row is not None]
  if not rows:
    parser.error(f"no prototype recordings in {args.directory}")
  print(HEADER)
  for row in rows:
    print(format_row(row))
  return 0


if __name__ == "__main__":
  sys.exit(main())
