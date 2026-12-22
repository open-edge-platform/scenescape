# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Load robot-vision scenario recordings for plots and videos.

A scenario directory holds up to four JSONL files, written by ScenarioRecorder
(controller/src/robot_vision/test/support/ScenarioRecorder.hpp):

- groundtruth.jsonl: canonical ground truth, optionally with size, rotation,
  velocity and a "truth" object (speed, yaw_rate, acceleration)
- detections.jsonl: canonical camera-data frames with 3D detections, optionally
  with a per-detection R ("measurement_noise_covariance")
- tracks.jsonl: canonical tracker output
- estimator.jsonl: one "config" line per track, then one "step" line per
  estimator step; steps whose detections carry R add "HPHt"; newer recordings add
  "measured", the fused "measurement" (z, R) and per motion model "models" (x, P,
  z_pred, Pyy, S and, when measured, K, innovation and the prior x, P)
and, from an observation replay (tools/tracker/evaluation/replay), two optional files:

- observation-data.jsonl: canonical observation processor output
  (tracker/schema/observation-data.schema.json); its times count from the same start
- replay_config.json: the replay's config; "footprint_z" tells that
  tracks and ground truth have z at the footprint base while the estimator state has
  the centre of mass

Any file may be missing, e.g. estimator.jsonl for real tracker output. An
evaluation pipeline run directory (pipeline_engine.py) is read the same way,
from the files in PIPELINE_RUN_FILES. Times are in seconds since the earliest
timestamp in the directory; ids are strings.

The recorder writes detections in scene coordinates (identity sensor pose) with
the ground-truth object id as detection id. A pipeline run's detections keep the
camera-data schema meaning instead: frame-local ids and positions in the sensor
frame. Scenario.detections_in_scene tells which of the two was loaded.
"""

import json
import math
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from utils.format_converters import stream_jsonl
from utils.timeline import parse_timestamp
from utils.tracks import match_tracks

VERTICAL_EPSILON = 1e-6  # [m] and [m/s] below this a z or vz value counts as no vertical motion

GROUND_TRUTH_FILE = "groundtruth.jsonl"
DETECTIONS_FILE = "detections.jsonl"
TRACKS_FILE = "tracks.jsonl"
ESTIMATOR_FILE = "estimator.jsonl"
OBSERVATIONS_FILE = "observation-data.jsonl"
REPLAY_CONFIG_FILE = "replay_config.json"
SCENARIO_FILES = (GROUND_TRUTH_FILE, DETECTIONS_FILE, TRACKS_FILE, ESTIMATOR_FILE)
# Where an evaluation pipeline run directory keeps the scenario files.
PIPELINE_RUN_FILES = {
  GROUND_TRUTH_FILE: "dataset/ground_truth.jsonl",
  DETECTIONS_FILE: "harness/inputs.jsonl",
  TRACKS_FILE: "harness/outputs.jsonl",
}

GROUND_TRUTH_COLUMNS = [
  "t", "object_id", "category", "x", "y", "z", "length", "width", "height", "yaw",
  "vx", "vy", "vz", "speed", "yaw_rate", "acceleration",
]
DETECTION_COLUMNS = [
  "t", "sensor_id", "object_id", "category", "x", "y", "z", "length", "width", "height", "yaw",
  "measurement_noise_cov",  # the detection's own R (7x7 array), None without one
]
TRACK_COLUMNS = [
  "t", "track_id", "category", "x", "y", "z", "length", "width", "height", "yaw", "vx", "vy", "vz",
]
OBSERVATION_COLUMNS = [
  "t", "camera_id", "detection_id", "category", "status", "depth_source", "x", "y", "z", "height",
  "noise_cov",                 # R (7x7 array), None without a measurement
  "ray_origin", "ray",         # (3,) arrays, None without frustum diagnostics
  "depth_est", "depth_sigma",  # [m], NaN without frustum diagnostics
]


@dataclass
class ModelTrace:  # pylint: disable=too-many-instance-attributes
  """One motion model's filter over the steps of a track; NaN where a step lacks the value.

  Gain and innovation are in measurement rows (config "measurement_names"); rows the update did
  not observe, e.g. yaw without orientation, are NaN.
  """

  state: np.ndarray                                # (N, states) after the step
  covariance: np.ndarray                           # (N, states, states)
  predicted_measurement: np.ndarray                # (N, 7)
  predicted_measurement_cov_without_noise: np.ndarray  # (N, 7, 7) Pyy = H P H^T
  predicted_measurement_cov: np.ndarray            # (N, 7, 7) S
  gain: np.ndarray                                 # (N, states, 7) K
  innovation: np.ndarray                           # (N, 7)
  prior_state: np.ndarray                          # (N, states) before the update
  prior_covariance: np.ndarray                     # (N, states, states)


@dataclass
class EstimatorTrace:  # pylint: disable=too-many-instance-attributes
  """Estimator steps of one track. Arrays are indexed by step, in file order."""

  config: Dict[str, Any]
  t: np.ndarray                          # (N,) [s]
  model_probability: np.ndarray          # (N, models)
  state: np.ndarray                      # (N, states), in config["state_names"] order
  covariance: np.ndarray                 # (N, states, states)
  predicted_measurement: np.ndarray      # (N, 7), NaN at init
  predicted_measurement_cov: np.ndarray  # (N, 7, 7), NaN at init
  # (N, 7, 7) H P H^T, S without R: written for steps whose detections carry their own R,
  # NaN otherwise
  predicted_state_measurement_cov: Optional[np.ndarray] = None
  # Newer recordings only, None in older ones: whether the step had a measurement, the fused
  # measurement z (N, 7) and its R (N, 7, 7), NaN without one, and the per-model filters.
  measured: Optional[np.ndarray] = None
  measurement: Optional[np.ndarray] = None
  measurement_noise: Optional[np.ndarray] = None
  models: List[ModelTrace] = field(default_factory=list)

  @property
  def motion_models(self) -> List[str]:
    """Motion model names, in the order of the model probabilities."""
    return list(self.config.get("motion_models", []))

  def state_index(self, name: str) -> int:
    """Index of a state such as "vx" or "yaw_rate" in the state vector."""
    return list(self.config["state_names"]).index(name)

  def has_state(self, name: str) -> bool:
    """True if `name` is in the state vector (e.g., old 12-state recordings lack "vz")."""
    return name in self.config.get("state_names", [])


@dataclass
class Scenario:
  """Contents of one scenario directory."""

  directory: Path
  start: Optional[datetime]
  ground_truth: pd.DataFrame
  detections: pd.DataFrame
  tracks: pd.DataFrame
  estimator: Dict[str, EstimatorTrace] = field(default_factory=dict)
  files: Dict[str, Path] = field(default_factory=dict)  # existing files by scenario file name
  # True when detections are in scene coordinates and their ids are ground-truth ids (a recording);
  # False for pipeline runs, so detections must not be compared with tracks or ground truth.
  detections_in_scene: bool = True
  # Times of all ground-truth frames, including frames without objects, which ground_truth omits.
  ground_truth_times: np.ndarray = field(default_factory=lambda: np.empty(0))
  # Observation processor measurements (observation-data.jsonl), one row per measurement.
  observations: pd.DataFrame = field(default_factory=lambda: pd.DataFrame(columns=OBSERVATION_COLUMNS))
  # True when tracks and ground truth have z at the footprint base but the estimator state the
  # centre of mass (replay_config.json "footprint_z" of an observation replay).
  footprint_z: bool = False

  @property
  def object_ids(self) -> List[str]:
    """Ground-truth object ids."""
    return sorted(self.ground_truth["object_id"].unique())

  @property
  def track_ids(self) -> List[str]:
    """Track ids in tracks.jsonl."""
    return sorted(self.tracks["track_id"].unique())

  @property
  def has_vertical_motion(self) -> bool:
    """True if any |z| or |vz| exceeds VERTICAL_EPSILON in ground truth, tracks or detections."""
    columns = []
    for table in (self.ground_truth, self.tracks, self.detections):
      for col_name in ("z", "vz"):
        if col_name in table.columns:
          columns.append(table[col_name])
    return _has_values_above(columns)


def _has_values_above(columns: List[pd.Series]) -> bool:
  """True if any column has values exceeding VERTICAL_EPSILON in absolute value, ignoring NaN."""
  for col in columns:
    if col.empty or col.isna().all():
      continue
    if np.nanmax(np.abs(col.to_numpy())) > VERTICAL_EPSILON:
      return True
  return False


def yaw_from_quaternion(rotation: Optional[Sequence[float]]) -> float:
  """Rotation about z of a quaternion [x, y, z, w]; NaN when there is none."""
  if not rotation:
    return math.nan
  qx, qy, qz, qw = rotation
  return math.atan2(2.0 * (qw * qz + qx * qy), 1.0 - 2.0 * (qy * qy + qz * qz))


def load_scenario(directory) -> Scenario:
  """Load a scenario directory or an evaluation pipeline run directory.

  Raises:
    FileNotFoundError: if the directory contains none of the scenario files.
  """
  directory = Path(directory)
  paths = {name: directory / name for name in SCENARIO_FILES}
  pipeline_run = False
  if not any(path.is_file() for path in paths.values()):
    pipeline_run = True
    paths = {name: directory / PIPELINE_RUN_FILES.get(name, name) for name in SCENARIO_FILES}
  if not any(path.is_file() for path in paths.values()):
    raise FileNotFoundError(f"No scenario files ({', '.join(SCENARIO_FILES)}) or evaluation "
                            f"pipeline run files in {directory}")

  raw = {name: _read(path) for name, path in paths.items()}
  timestamps = [stamp for lines in raw.values() for stamp, _ in lines if stamp is not None]
  start = min(timestamps) if timestamps else None

  def seconds(stamp: datetime) -> float:
    return (stamp - start).total_seconds()

  return Scenario(
    directory=directory,
    start=start,
    ground_truth=_ground_truth(raw[GROUND_TRUTH_FILE], seconds),
    detections=_detections(raw[DETECTIONS_FILE], seconds),
    tracks=_tracks(raw[TRACKS_FILE], seconds),
    estimator=_estimator(raw[ESTIMATOR_FILE], seconds),
    files={name: path for name, path in paths.items() if path.is_file()},
    detections_in_scene=not pipeline_run,
    ground_truth_times=np.array(sorted({seconds(stamp) for stamp, _ in raw[GROUND_TRUTH_FILE]
                                        if stamp is not None})),
    observations=_observations(_read(directory / OBSERVATIONS_FILE), seconds),
    footprint_z=_footprint_z(directory / REPLAY_CONFIG_FILE),
  )


def _frame_rate(times: np.ndarray) -> Optional[float]:
  times = np.unique(times)
  if len(times) < 2:
    return None
  return 1.0 / float(np.median(np.diff(times)))


def frame_rate(table: pd.DataFrame) -> Optional[float]:
  """Frame rate from the median interval between distinct times; None for fewer than two."""
  return _frame_rate(table["t"].to_numpy())


def ground_truth_frame_rate(scenario: Scenario) -> Optional[float]:
  """Ground-truth frame rate from all its frames, as TrackEval sees them; None for fewer than two.

  Unlike frame_rate(scenario.ground_truth), frames without objects count.
  """
  return _frame_rate(scenario.ground_truth_times)


def match_tracks_to_truth(scenario: Scenario, fps: Optional[float] = None,
                          space: str = "xyz") -> List[Tuple[str, str]]:
  """(track_id, object_id) pairs from utils.tracks.match_tracks.

  Times are quantized to frames at `fps`, by default the ground-truth frame rate. Frames
  count from the first track or ground-truth sample, as in the evaluators
  (utils.timeline.reference_timestamp); an earlier detection must not shift the grid.
  Pairs need utils.tracks.MIN_OVERLAP_FRAMES shared frames. `space` selects the axes of the
  distance ("xyz", "xy" or "z"); a position without a z is compared in the plane.
  """
  fps = fps or ground_truth_frame_rate(scenario)
  if fps is None or scenario.tracks.empty:
    return []
  origin = min(table["t"].min() for table in (scenario.tracks, scenario.ground_truth)
               if not table.empty)

  def positions(table: pd.DataFrame, id_column: str) -> Dict[str, Dict[int, tuple]]:
    result: Dict[str, Dict[int, tuple]] = {}
    for item_id, t, x, y, z in zip(table[id_column], table["t"], table["x"], table["y"],
                                   table["z"]):
      point = (x, y) if math.isnan(z) else (x, y, z)
      result.setdefault(item_id, {})[round((t - origin) * fps)] = point
    return result

  return match_tracks(positions(scenario.tracks, "track_id"),
                      positions(scenario.ground_truth, "object_id"), space)


def align_track_to_truth(scenario: Scenario, track_id: str, object_id: Optional[str] = None,
                         tolerance: float = 1e-3) -> pd.DataFrame:
  """Rows of one track with the ground truth of one object at the same time.

  The object id defaults to the track id. Ground-truth columns get a "_gt"
  suffix; they are NaN where no ground truth lies within `tolerance` seconds,
  e.g. while the track coasts after the ground truth ends.
  """
  object_id = track_id if object_id is None else object_id
  track = scenario.tracks[scenario.tracks["track_id"] == track_id].sort_values("t")
  truth = scenario.ground_truth[scenario.ground_truth["object_id"] == object_id].sort_values("t")
  truth = truth.drop(columns=["object_id"]).add_suffix("_gt").rename(columns={"t_gt": "t"})
  return pd.merge_asof(track.reset_index(drop=True), truth.reset_index(drop=True), on="t",
                       direction="nearest", tolerance=tolerance)


def _read(path: Path) -> List[Tuple[Optional[datetime], Dict[str, Any]]]:
  if not path.is_file():
    return []
  lines = []
  for record in stream_jsonl(str(path)):
    stamp = record.get("timestamp")
    lines.append((parse_timestamp(stamp) if stamp else None, record))
  return lines


def _table(rows: List[Dict[str, Any]], columns: List[str]) -> pd.DataFrame:
  table = pd.DataFrame(rows, columns=columns).astype({"t": float})
  return table.sort_values("t", kind="stable").reset_index(drop=True)


def _vector(values: Optional[Sequence[float]], size: int) -> List[float]:
  return list(values) if values else [math.nan] * size


def _ground_truth(lines, seconds) -> pd.DataFrame:
  rows = []
  for stamp, frame in lines:
    for obj in frame.get("objects", []):
      x, y, z = _vector(obj.get("translation"), 3)
      length, width, height = _vector(obj.get("size"), 3)
      vx, vy, vz = _vector(obj.get("velocity"), 3)
      truth = obj.get("truth", {})
      rows.append({
        "t": seconds(stamp), "object_id": str(obj["id"]), "category": obj.get("category", ""),
        "x": x, "y": y, "z": z, "length": length, "width": width, "height": height,
        "yaw": yaw_from_quaternion(obj.get("rotation")), "vx": vx, "vy": vy, "vz": vz,
        "speed": truth.get("speed", math.hypot(vx, vy)),
        "yaw_rate": truth.get("yaw_rate", math.nan),
        "acceleration": truth.get("acceleration", math.nan),
      })
  return _table(rows, GROUND_TRUTH_COLUMNS)


def _detections(lines, seconds) -> pd.DataFrame:
  rows = []
  for stamp, frame in lines:
    for category, objects in frame.get("objects", {}).items():
      for obj in objects:
        # Pixel-only detections have no world position.
        if "translation" not in obj:
          continue
        x, y, z = obj["translation"]
        length, width, height = _vector(obj.get("size"), 3)
        rows.append({
          "t": seconds(stamp), "sensor_id": frame.get("id", ""),
          "object_id": str(obj["id"]) if "id" in obj else "", "category": category,
          "x": x, "y": y, "z": z, "length": length, "width": width, "height": height,
          "yaw": yaw_from_quaternion(obj.get("rotation")),
          "measurement_noise_cov": (np.asarray(obj["measurement_noise_covariance"], dtype=float)
                                    if "measurement_noise_covariance" in obj else None),
        })
  return _table(rows, DETECTION_COLUMNS)


def _tracks(lines, seconds) -> pd.DataFrame:
  rows = []
  for stamp, frame in lines:
    for obj in frame.get("objects", []):
      x, y, z = obj["translation"]
      length, width, height = _vector(obj.get("size"), 3)
      vx, vy, vz = _vector(obj.get("velocity"), 3)
      rows.append({
        "t": seconds(stamp), "track_id": str(obj["id"]),
        "category": obj.get("category", obj.get("type", "")),
        "x": x, "y": y, "z": z, "length": length, "width": width, "height": height,
        "yaw": yaw_from_quaternion(obj.get("rotation")), "vx": vx, "vy": vy, "vz": vz,
      })
  return _table(rows, TRACK_COLUMNS)


def _footprint_z(path: Path) -> bool:
  if not path.is_file():
    return False
  with open(path, encoding="utf-8") as stream:
    return bool(json.load(stream).get("footprint_z", False))


def _observations(lines, seconds) -> pd.DataFrame:
  rows = []
  for stamp, frame in lines:
    if stamp is None:  # the schema requires a timestamp; such a frame cannot be placed in time
      continue
    for entry in frame.get("measurements", []):
      rows.append({"t": seconds(stamp), "camera_id": frame.get("camera_id", ""), **_observation(entry)})
  return _table(rows, OBSERVATION_COLUMNS)


def _observation(entry: Dict[str, Any]) -> Dict[str, Any]:
  """OBSERVATION_COLUMNS of one measurement entry, without t and camera_id."""
  measurement = entry.get("measurement")
  mean = measurement["mean"] if measurement else [math.nan] * 7
  frustum = entry.get("frustum") or {}
  return {
    "detection_id": str(entry.get("detection_id", "")), "category": entry.get("category", ""),
    "status": entry.get("status", ""), "depth_source": entry.get("depth_source", ""),
    "x": mean[0], "y": mean[1], "z": mean[2], "height": mean[5],
    "noise_cov": np.asarray(measurement["noise_covariance"], dtype=float) if measurement else None,
    "ray_origin": _array(frustum.get("ray_origin")), "ray": _array(frustum.get("ray")),
    "depth_est": frustum.get("depth_est", math.nan), "depth_sigma": frustum.get("depth_sigma", math.nan),
  }


def _array(values: Optional[Sequence[float]]) -> Optional[np.ndarray]:
  return np.asarray(values, dtype=float) if values is not None else None


def _estimator(lines, seconds) -> Dict[str, EstimatorTrace]:
  configs = {}
  steps: Dict[str, List[Tuple[datetime, Dict[str, Any]]]] = {}
  for stamp, record in lines:
    track_id = str(record["track_id"])
    if record["type"] == "config":
      configs[track_id] = record
    elif record["type"] == "step":
      steps.setdefault(track_id, []).append((stamp, record))
  return {
    track_id: _trace(configs.get(track_id, {}), track_steps, seconds)
    for track_id, track_steps in steps.items()
  }


def _stack(values: List[Any], shape: Tuple[int, ...]) -> np.ndarray:
  """Values as one array, NaN for a missing (None) value."""
  return np.array([np.asarray(value, dtype=float) if value is not None else np.full(shape, math.nan)
                   for value in values]).reshape((len(values), *shape))


def _in_rows(values: Optional[Sequence[Any]], rows: Optional[Sequence[int]], size: int,
             states: int = 0) -> np.ndarray:
  """Innovation (size,) or gain (states, size) of the observed rows, NaN in the others."""
  shape = (states, size) if states else (size,)
  result = np.full(shape, math.nan)
  if values is None or rows is None:
    return result
  values = np.asarray(values, dtype=float)
  if states:
    result[:, list(rows)] = values.reshape(states, len(rows))
  else:
    result[list(rows)] = values
  return result


def _models(steps, states: int, measurements: int) -> List[ModelTrace]:
  count = max((len(step.get("models") or []) for _, step in steps), default=0)
  result = []
  for index in range(count):
    models = [(step.get("models") or [None] * count)[index] or {} for _, step in steps]
    prior = [model.get("prior") or {} for model in models]
    result.append(ModelTrace(
      state=_stack([model.get("x") for model in models], (states,)),
      covariance=_stack([model.get("P") for model in models], (states, states)),
      predicted_measurement=_stack([model.get("z_pred") for model in models], (measurements,)),
      predicted_measurement_cov_without_noise=_stack([model.get("Pyy") for model in models],
                                                     (measurements, measurements)),
      predicted_measurement_cov=_stack([model.get("S") for model in models], (measurements, measurements)),
      gain=np.array([_in_rows(model.get("K"), model.get("observed_rows"), measurements, states)
                     for model in models]).reshape(len(models), states, measurements),
      innovation=np.array([_in_rows(model.get("innovation"), model.get("observed_rows"), measurements)
                           for model in models]).reshape(len(models), measurements),
      prior_state=_stack([item.get("x") for item in prior], (states,)),
      prior_covariance=_stack([item.get("P") for item in prior], (states, states)),
    ))
  return result


def _trace(config, steps, seconds) -> EstimatorTrace:
  def stack(key: str, shape: Tuple[int, ...]) -> np.ndarray:
    return _stack([step.get(key) for _, step in steps], shape)

  states = len(steps[0][1]["x"])
  measurements = len(next((step["z_pred"] for _, step in steps if step["z_pred"] is not None),
                          config.get("measurement_names", [])))
  newer = any("measured" in step for _, step in steps)
  fused = [step.get("measurement") or {} for _, step in steps]
  return EstimatorTrace(
    config=config,
    t=np.array([seconds(stamp) for stamp, _ in steps]),
    model_probability=stack("mu", (len(steps[0][1]["mu"]),)),
    state=stack("x", (states,)),
    covariance=stack("P", (states, states)),
    predicted_measurement=stack("z_pred", (measurements,)),
    predicted_measurement_cov=stack("S", (measurements, measurements)),
    predicted_state_measurement_cov=stack("HPHt", (measurements, measurements)),
    measured=np.array([bool(step.get("measured", False)) for _, step in steps]) if newer else None,
    measurement=_stack([item.get("z") for item in fused], (measurements,)) if newer else None,
    measurement_noise=(_stack([item.get("R") for item in fused], (measurements, measurements))
                       if newer else None),
    models=_models(steps, states, measurements) if newer else [],
  )
