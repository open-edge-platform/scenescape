# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Replays prototype measurements of the Rolling Terrain dataset through robot-vision.

Experimental, in development. For each variant of frustum_prototype.VARIANTS it writes a replay
input (observation data built from the dataset boxes, ground truth, replay_config.json) and runs
Stage 2 of the observation replay on it, so a fix is evaluated at tracker level before it exists
in the kernel or the service.

Usage (from tools/tracker/evaluation, in its virtual environment):
  python -m replay.experimental.inject_measurements --output DIR [--variants NAME ...] [--window-s S]
      [--no-split] [--sweep FILE] [--dataset DIR] [--tracker-config FILE] [--rv-tests PATH] [--write-only]
  python -m replay.experimental.summarize_prototypes DIR

Output: DIR/<variant>/replay_input/, rv_tests.log and scenarios/ReplayScenarioTest.ReplaysObservations/<case>/.
The first timestamp is fed one camera per track() call (run_replay.py --split first) unless --no-split.
"""

import argparse
import shutil
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

# pylint: disable=wrong-import-position
from datasets.rolling_terrain_dataset import RollingTerrainDataset  # noqa: E402
from replay.client import observation_data  # noqa: E402
from replay.experimental.frustum_prototype import (  # noqa: E402
  VARIANTS, Camera, FixSet, Mesh, build_measurement, load_cameras,
)
from replay.replay_config import build_replay_config, sweep_variants  # noqa: E402
from replay.run_replay import DEFAULT_CATEGORY, DEFAULT_RV_TESTS, run_rv_replay  # noqa: E402
from utils.format_converters import read_json, write_json, write_jsonl  # noqa: E402
from utils.timeline import parse_timestamp  # noqa: E402
# pylint: enable=wrong-import-position

EVALUATION_DIR = Path(__file__).resolve().parents[2]
DEFAULT_DATASET = EVALUATION_DIR.parents[2] / "tests" / "system" / "metric" / "rolling_terrain_dataset"
DEFAULT_TRACKER_CONFIG = (EVALUATION_DIR / "pipeline_configs" / "black_box_rolling_terrain" / "config"
                          / "tracker_service_mahalanobis.json")
MODE = "full"
SCORE_SIGMA_M = 30.0  # frustum.cpp SIGMA_CHAR_M


def measurement_entry(detection_id: str, category: str, box: Dict[str, float], camera: Camera,
                      fixes: FixSet, mesh: Optional[Mesh]) -> Dict[str, Any]:
  """Canonical observation-data measurement of one pixel box (x, y, width, height)."""
  corners = [box["x"], box["y"], box["x"] + box["width"], box["y"] + box["height"]]
  measurement = build_measurement(camera, corners, fixes, mesh)
  entry: Dict[str, Any] = {"detection_id": detection_id, "category": category}
  if measurement is None:
    return {**entry, "status": "depth_unobservable"}
  position_covariance = measurement.covariance[:3, :3]
  return {
    **entry,
    "status": "ok",
    "depth_source": measurement.depth_source,
    "measurement": {
      "mean": measurement.mean.tolist(),
      "noise_covariance": measurement.covariance.tolist(),
      "z_measured": True,
      "has_orientation": False,
    },
    "frustum": {
      "ray_origin": camera.position.tolist(),
      "ray": measurement.ray.tolist(),
      "mean": (camera.position + measurement.depth * measurement.ray).tolist(),
      "covariance": position_covariance.tolist(),
      "depth_est": measurement.depth,
      "depth_sigma": measurement.depth_sigma,
      "depth_lo": 0.0,
      "depth_hi": 0.0,
      "score": SCORE_SIGMA_M ** 2 / (SCORE_SIGMA_M ** 2 + measurement.depth_sigma ** 2),
      "edge_valid_mask": 15,
    },
  }


def observation_lines(frames: Sequence[Dict[str, Any]], scene_id: str, cameras: Dict[str, Camera],
                      fixes: FixSet, mesh: Optional[Mesh]) -> List[Dict[str, Any]]:
  """One canonical observation-data line per camera frame."""
  lines = []
  for frame in frames:
    camera = cameras[frame["id"]]
    measurements = [measurement_entry(detection_id, category, box, camera, fixes, mesh)
                    for category, boxes in sorted(observation_data.frame_boxes(frame).items())
                    for detection_id, box in boxes]
    lines.append(observation_data.observation_frame(scene_id, frame["id"], frame["timestamp"], MODE, measurements))
  return lines


def window_frames(dataset: RollingTerrainDataset, window_s: Optional[float]) -> List[Dict[str, Any]]:
  """Dataset frames, limited to the first ``window_s`` seconds when given; sets the dataset's time range."""
  frames = list(dataset.get_inputs())
  if window_s is None or not frames:
    return frames
  start = frames[0]["timestamp"]
  end = parse_timestamp(start) + timedelta(seconds=window_s)
  dataset.set_time_range(start, end.strftime("%Y-%m-%dT%H:%M:%S.") + f"{end.microsecond // 1000:03d}Z")
  return list(dataset.get_inputs())


def write_replay_input(directory: Path, dataset: RollingTerrainDataset, lines: Sequence[Dict[str, Any]],
                       replay_config: Dict[str, Any]) -> Path:
  """replay_input/ of one variant: observation data, ground truth and replay_config.json."""
  replay_input = directory / "replay_input"
  replay_input.mkdir(parents=True, exist_ok=True)
  dataset.set_output_folder(directory / "dataset")
  shutil.copy(dataset.get_ground_truth(), replay_input / "groundtruth.jsonl")
  write_jsonl(iter(lines), str(replay_input / "observation-data.jsonl"))
  write_json(replay_config, str(replay_input / "replay_config.json"))
  return replay_input


def _parse_args(argv: Optional[Sequence[str]]) -> argparse.Namespace:
  parser = argparse.ArgumentParser(description=__doc__.split("\n\n", maxsplit=1)[0])
  parser.add_argument("--output", type=Path, required=True, help="output directory, one subdirectory per variant")
  parser.add_argument("--variants", nargs="+", choices=sorted(VARIANTS), default=sorted(VARIANTS))
  parser.add_argument("--window-s", type=float, help="replay only the first S seconds (default: whole dataset)")
  parser.add_argument("--no-split", action="store_true", help="feed all cameras of the first timestamp at once")
  parser.add_argument("--sweep", type=Path, help="YAML with replay variants (see replay/replay_config.py)")
  parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET, help="Rolling Terrain dataset directory")
  parser.add_argument("--tracker-config", type=Path, default=DEFAULT_TRACKER_CONFIG)
  parser.add_argument("--rv-tests", type=Path, default=DEFAULT_RV_TESTS, help="RobotVisionTests with RapidJSON")
  parser.add_argument("--category", default=DEFAULT_CATEGORY)
  parser.add_argument("--write-only", action="store_true", help="write the replay inputs, do not replay")
  return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
  args = _parse_args(argv)
  if not args.write_only and not args.rv_tests.is_file():
    print(f"RobotVisionTests not found: {args.rv_tests} (build it with: make -C tracker build-debug)",
          file=sys.stderr)
    return 2
  dataset = RollingTerrainDataset(str(args.dataset))
  frames = window_frames(dataset, args.window_s)
  scene = dataset.get_scene_config()
  cameras = load_cameras(scene)
  mesh = Mesh.from_glb(Path(scene["map"]))
  sweep = None
  if args.sweep:
    with open(args.sweep, encoding="utf-8") as stream:
      sweep = sweep_variants(yaml.safe_load(stream))
  split = [] if args.no_split or not frames else [frames[0]["timestamp"]]
  replay_config = build_replay_config(read_json(str(args.tracker_config)), args.category, sweep,
                                      split_timestamps=split)

  for name in args.variants:
    directory = args.output / name
    lines = observation_lines(frames, scene["uid"], cameras, VARIANTS[name], mesh)
    replay_input = write_replay_input(directory, dataset, lines, replay_config)
    if args.write_only:
      print(f"{name}: {replay_input}")
      continue
    shutil.rmtree(directory / "scenarios", ignore_errors=True)
    run_rv_replay(args.rv_tests, replay_input, directory / "scenarios", directory / "rv_tests.log")
  return 0


if __name__ == "__main__":
  sys.exit(main())
