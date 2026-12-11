# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Observation replay of a black-box pipeline config, for debugging the tracker internals.

Stage 1 runs the dataset frames of the config (time window included) through the observation
processor service of ``harness.config.observation_processor``, with the diagnostics on. Stage 2
replays the measurements through robot-vision (``ReplayScenarioTest`` in RobotVisionTests) with the
``tracking`` settings of the config's Tracker Service config, once per sweep variant, and records
the tracker input, the fused measurements, the UKF-IMM internals and the tracks as a scenario
recording for tools/tracker/evaluation/visualization.

Usage (from tools/tracker/evaluation):
  python -m replay.run_replay PIPELINE_YAML [--rv-tests PATH] [--output DIR] [--sweep FILE]
                              [--observations FILE] [--category NAME] [--split TIMESTAMP|first ...]
                              [--black-box RUN_DIR] [--skip S] [--stage1-only] [--axis-aware-sizing]

--split feeds the cameras of a timestamp in separate track() calls, as a live split chunk
(temporary, see the Replay tool section of .github/plans/plan-observation-replay.md); ``first`` is the first frame.

With --black-box the "baseline" variant (else the first) is checked for parity with that run
(replay/compare_runs.py); the exit code is 1 when it fails.

Output: <output>/<run-ID>/ with config/, dataset/ground_truth.jsonl,
replay_input/{inputs,observation-data,groundtruth}.jsonl + replay_config.json, rv_tests.log and
scenarios/ReplayScenarioTest.ReplaysObservations/<variant>/ (the recordings).
"""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# pylint: disable=wrong-import-position
from harnesses.black_box_harness.observation_processor_service import (  # noqa: E402
  parse_observation_processor,
)
from pipeline_engine import PipelineEngine  # noqa: E402
from replay.compare_runs import DEFAULT_SKIP_S, compare_runs, format_report  # noqa: E402
from replay.process_observations import process_observations  # noqa: E402
from replay.replay_config import BASELINE, build_replay_config, sweep_variants  # noqa: E402
from run_black_box_evaluation import resolve_config_paths  # noqa: E402
from utils.format_converters import read_json, stream_jsonl, write_json, write_jsonl  # noqa: E402
from utils.timeline import parse_timestamp  # noqa: E402
# pylint: enable=wrong-import-position

EVALUATION_DIR = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = EVALUATION_DIR / "output" / "replay"
DEFAULT_RV_TESTS = (EVALUATION_DIR.parents[2] / "tracker" / "build-debug" / "robot_vision" / "test"
                    / "RobotVisionTests")
DEFAULT_CATEGORY = "person"
REPLAY_TEST = "ReplayScenarioTest.ReplaysObservations"


def rv_test_command(rv_tests: Path) -> List[str]:
  """Command of the replay test; sources the Conan run environment of a Tracker Service build.

  RobotVisionTests of ``make -C tracker build-debug`` (build-debug/robot_vision/test/) links Conan
  libraries, so build-debug/conanrun.sh is sourced when it exists.
  """
  test = [str(rv_tests), f"--gtest_filter={REPLAY_TEST}"]
  conanrun = rv_tests.resolve().parents[2] / "conanrun.sh"
  if conanrun.is_file():
    return ["bash", "-c", '. "$1" && shift && exec "$@"', "bash", str(conanrun), *test]
  return test


def run_rv_replay(rv_tests: Path, replay_input: Path, scenarios: Path, log_file: Path) -> List[Path]:
  """Run the replay test; returns the recorded variant directories in config order.

  Raises:
    RuntimeError: If the test fails or is skipped.
  """
  env = {**os.environ, "RV_REPLAY_DIR": str(replay_input), "RV_SCENARIO_DIR": str(scenarios)}
  result = subprocess.run(rv_test_command(rv_tests), env=env, capture_output=True, text=True,
                          check=False)
  log_file.write_text(result.stdout + result.stderr, encoding="utf-8")
  for line in result.stdout.splitlines():
    if line.startswith("[replay]"):
      print(line)
  if result.returncode != 0 or "[  PASSED  ] 1 test" not in result.stdout:
    raise RuntimeError(f"{REPLAY_TEST} did not pass (exit code {result.returncode}); see {log_file}")
  config = read_json(str(replay_input / "replay_config.json"))
  return [scenarios / REPLAY_TEST / variant["name"] for variant in config["variants"]]


def parity_variant(variants: Sequence[Path]) -> Path:
  """The variant checked against the black-box run: "baseline" if there is one, else the first."""
  return next((variant for variant in variants if variant.name == BASELINE["name"]), variants[0])


def _load_engine(cfg: Dict[str, Any], config_name: str) -> PipelineEngine:
  """PipelineEngine with the dataset of *cfg*, which creates the run directory."""
  with tempfile.TemporaryDirectory() as tmp_dir:
    tmp_path = Path(tmp_dir) / config_name
    tmp_path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    return PipelineEngine().load_configuration(str(tmp_path))


def prepare_run(config_path: Path, output: Path):
  """Load the pipeline config into a replay run directory.

  Returns:
    (cfg, run_dir, dataset)
  """
  with open(config_path, encoding="utf-8") as stream:
    cfg = resolve_config_paths(yaml.safe_load(stream))
  cfg["pipeline"]["output"]["path"] = str(output)
  cfg["pipeline"]["run_name"] = f"{cfg['pipeline'].get('run_name', 'run')}-Replay"
  engine = _load_engine(cfg, config_path.name)
  # The engine exposes its configured dataset and run directory only as attributes.
  return cfg, engine._output_path, engine._dataset  # pylint: disable=protected-access


def resolve_split_timestamps(requested: Sequence[str], observations: Path) -> List[str]:
  """Frame timestamps of *requested* (ISO 8601 or ``first``) as written in *observations*.

  Raises:
    ValueError: If a timestamp has no frame.
  """
  frames = {}
  for line in stream_jsonl(str(observations)):
    frames.setdefault(parse_timestamp(line["timestamp"]), line["timestamp"])
  if requested and not frames:
    raise ValueError(f"--split: {observations} has no frames")
  resolved = []
  for timestamp in requested:
    if timestamp == "first":
      resolved.append(frames[min(frames)])
      continue
    found = frames.get(parse_timestamp(timestamp))
    if found is None:
      raise ValueError(f"--split {timestamp}: no frame at this timestamp")
    resolved.append(found)
  return sorted(set(resolved), key=parse_timestamp)


def write_replay_input(cfg: Dict[str, Any], run_dir: Path, dataset, args) -> Path:
  """Stage 1: replay_input/ with observation data, ground truth and replay_config.json."""
  harness_cfg = cfg["harness"]["config"]
  replay_input = run_dir / "replay_input"
  replay_input.mkdir(parents=True, exist_ok=True)
  shutil.copy(dataset.get_ground_truth(), replay_input / "groundtruth.jsonl")

  observations = replay_input / "observation-data.jsonl"
  if args.observations:
    shutil.copy(args.observations, observations)
  else:
    settings = parse_observation_processor(harness_cfg.get("observation_processor"))
    if not settings.enabled:
      raise ValueError("harness.config.observation_processor must be enabled (or pass --observations)")
    frames = list(dataset.get_inputs())
    write_jsonl(iter(frames), str(replay_input / "inputs.jsonl"))
    lines = process_observations(
      frames, dataset.get_scene_config(), settings,
      broker_image=harness_cfg["broker_image"], work_dir=run_dir,
      object_classes=harness_cfg.get("object_classes") or [], axis_aware_sizing=args.axis_aware_sizing)
    write_jsonl(iter(lines), str(observations))

  tracker_config = read_json(harness_cfg["tracker_config_path"])
  variants = None
  if args.sweep:
    with open(args.sweep, encoding="utf-8") as stream:
      variants = sweep_variants(yaml.safe_load(stream))
  write_json(build_replay_config(tracker_config, args.category, variants,
                                 split_timestamps=resolve_split_timestamps(args.split, observations),
                                 camera_order=harness_cfg.get("camera_order") or []),
             str(replay_input / "replay_config.json"))
  return replay_input


def _parse_args(argv: Optional[Sequence[str]]) -> argparse.Namespace:
  parser = argparse.ArgumentParser(description=__doc__.split("\n\n", maxsplit=1)[0])
  parser.add_argument("config", type=Path, help="black-box pipeline YAML with the observation processor")
  parser.add_argument("--rv-tests", type=Path, default=DEFAULT_RV_TESTS,
                      help=f"RobotVisionTests built with RapidJSON (default {DEFAULT_RV_TESTS})")
  parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT,
                      help=f"base output directory (default {DEFAULT_OUTPUT})")
  parser.add_argument("--sweep", type=Path, help="YAML with replay variants (see replay/replay_config.py)")
  parser.add_argument("--observations", type=Path,
                      help="reuse this observation-data.jsonl instead of running stage 1")
  parser.add_argument("--category", default=DEFAULT_CATEGORY, help="object category to replay")
  parser.add_argument("--axis-aware-sizing", action="store_true",
                      help="stage 1: set axis_aware_sizing on every detection (the Tracker Service leaves it "
                           "unset); no parity with a black-box run")
  parser.add_argument("--split", action="append", default=[], metavar="TIMESTAMP",
                      help="feed the cameras of this timestamp (ISO 8601, or 'first') one per track() call; "
                           "repeatable")
  parser.add_argument("--black-box", type=Path,
                      help="black-box run directory of the same config to check parity against")
  parser.add_argument("--skip", type=float, default=DEFAULT_SKIP_S,
                      help=f"seconds of the parity check to skip at the start (default {DEFAULT_SKIP_S})")
  parser.add_argument("--stage1-only", action="store_true", help="stop after the observation processing")
  return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
  args = _parse_args(argv)
  if not args.stage1_only and not args.rv_tests.is_file():
    print(f"RobotVisionTests not found: {args.rv_tests} (build it with: make -C tracker build-debug)",
          file=sys.stderr)
    return 2
  cfg, run_dir, dataset = prepare_run(args.config, args.output)
  replay_input = write_replay_input(cfg, run_dir, dataset, args)
  print(f"Replay input: {replay_input}")
  if args.stage1_only:
    return 0

  variants = run_rv_replay(args.rv_tests, replay_input, run_dir / "scenarios", run_dir / "rv_tests.log")
  for variant in variants:
    print(f"Recording: {variant}")
  reference = parity_variant(variants)
  status = 0
  if args.black_box:
    # Only the reference variant replays the black-box config; the others differ on purpose.
    report = compare_runs(reference, args.black_box, skip_s=args.skip)
    print(f"\n{format_report(report)}")
    status = 0 if report["parity"] else 1
  print(f"\nPlot:      python visualization/plot_scenario.py {reference}"
        f"\nRender:    python visualization/render_video.py {reference} --zoom <object id> --uncertainty"
        f"\nSummarize: python -m replay.summarize_variants {run_dir}")
  return status


if __name__ == "__main__":
  sys.exit(main())
