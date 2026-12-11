# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Measurement and estimator uncertainty of an observation replay, per camera ray.

Reads what visualization.scenario_data loads from a replay recording: the observation processor
measurements of each camera (observation-data.jsonl, with the frustum ray) and the estimator steps
with the fused measurement z, R_f and the per-model filters. Every position is compared in the
camera's ray frame: along the ray (depth), across it in the plane, and across it vertically.

Positions are centres of mass, as in the estimator state; with Scenario.footprint_z the ground truth
is raised by half the object height. The prior of a step is the combined prediction: z_pred and
HPHt (H selects x, y, z, so HPHt's position block is the prior position covariance).
"""

import math
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
from scipy.stats import chi2

from visualization.scenario_data import EstimatorTrace, Scenario

AXES = ("along", "across", "vertical")
CHI2_PROBABILITY = 0.95
MAX_RAY_DISTANCE_M = 1.5  # an observation belongs to the object nearest its ray, up to this distance
TIME_TOLERANCE_S = 1e-3
POSITION_ROWS = [0, 1, 2]  # x, y, z in the measurement vector
QUANTITIES = ("meas_err", "meas_sigma", "track_err", "prior_err", "prior_sigma", "posterior_sigma",
              "fused_sigma", "innovation", "innovation_sigma", "shift")


def chi2_band(dof: int, probability: float = CHI2_PROBABILITY) -> Tuple[float, float]:
  """Two-sided χ² interval holding `probability` of a consistent filter's NIS or NEES."""
  tail = (1.0 - probability) / 2.0
  return float(chi2.ppf(tail, dof)), float(chi2.ppf(1.0 - tail, dof))


def ray_basis(ray: Sequence[float]) -> np.ndarray:
  """Rows: unit ray, horizontal unit across it (left of the ray), and the vertical one across it."""
  along = np.asarray(ray, dtype=float)
  along = along / np.linalg.norm(along)
  across = np.array([-along[1], along[0], 0.0])
  norm = np.linalg.norm(across)
  across = across / norm if norm > 1e-9 else np.array([1.0, 0.0, 0.0])
  return np.vstack([along, across, np.cross(along, across)])


def position_states(trace: EstimatorTrace) -> List[int]:
  """State indices of x, y and z."""
  return [trace.state_index(name) for name in ("x", "y", "z")]


def has_internals(trace: Optional[EstimatorTrace]) -> bool:
  """True for a trace with the fused measurement and per-model filters (newer recordings)."""
  return trace is not None and trace.measured is not None and bool(trace.models)


def truth_centres(scenario: Scenario, object_id: str) -> pd.DataFrame:
  """Ground truth of one object with x, y, z at the centre of mass (t, x, y, z, height)."""
  truth = scenario.ground_truth[scenario.ground_truth["object_id"] == object_id]
  truth = truth[["t", "x", "y", "z", "height"]].sort_values("t").reset_index(drop=True)
  if scenario.footprint_z:
    height = truth["height"]
    if height.isna().all():
      height = _observed_height(scenario)
    truth["z"] = truth["z"] + height / 2.0
  return truth


def _observed_height(scenario: Scenario) -> float:
  heights = scenario.observations["height"].dropna()
  return float(heights.median()) if not heights.empty else math.nan


def _at(table: pd.DataFrame, t: float) -> Optional[pd.Series]:
  if table.empty:
    return None
  index = int(np.argmin(np.abs(table["t"].to_numpy() - t)))
  row = table.iloc[index]
  return row if abs(row["t"] - t) <= TIME_TOLERANCE_S else None


def _step_at(trace: EstimatorTrace, t: float) -> Optional[int]:
  """Last step at time t (a split timestamp has several)."""
  matches = np.flatnonzero(np.abs(trace.t - t) <= TIME_TOLERANCE_S)
  return int(matches[-1]) if len(matches) else None


def _sigmas(basis: np.ndarray, covariance: np.ndarray) -> np.ndarray:
  return np.sqrt(np.clip(np.diag(basis @ covariance @ basis.T), 0.0, None))


def _nan3() -> np.ndarray:
  return np.full(3, math.nan)


def object_observations(scenario: Scenario, object_id: str) -> pd.DataFrame:
  """Measurements with a ray whose ray passes nearest to `object_id`, within MAX_RAY_DISTANCE_M."""
  observations = scenario.observations
  observations = observations[(observations["status"] == "ok") & observations["ray"].notna()]
  if observations.empty:
    return observations
  centres = {item: truth_centres(scenario, item) for item in scenario.object_ids}
  keep = []
  for row in observations.itertuples():
    distances = {}
    for item, truth in centres.items():
      sample = _at(truth, row.t)
      if sample is not None:
        offset = sample[["x", "y", "z"]].to_numpy(dtype=float) - row.ray_origin
        distances[item] = float(np.linalg.norm(ray_basis(row.ray)[1:] @ offset))
    nearest = min(distances, key=distances.get) if distances else None
    keep.append(nearest == object_id and distances[nearest] <= MAX_RAY_DISTANCE_M)
  return observations[np.array(keep, dtype=bool)]


def ray_table(scenario: Scenario, track_id: str, object_id: str) -> pd.DataFrame:
  """One row per measurement of `object_id`'s cameras, in that camera's ray frame.

  Columns: t, camera_id, cameras (cameras measuring the object at t), depth_sigma, measured, and
  <quantity>_<axis> for each of QUANTITIES and AXES:
    meas_err          camera measurement - truth
    meas_sigma        σ of the camera's R
    track_err         posterior estimate - truth; prior_err: prior (z_pred) - truth
    prior_sigma       σ of the prior position covariance (HPHt); posterior_sigma: of P
    fused_sigma       σ of the fused R_f the track was corrected with
    innovation        fused z - z_pred; innovation_sigma: σ of HPHt + R_f
    shift             posterior - prior
  and gain_<model>: r^T K_pos r of each motion model (share of the innovation along the ray that
  the update applies). Estimator columns are NaN without a step at t or without its value.
  """
  trace = scenario.estimator.get(track_id)
  observations = object_observations(scenario, object_id)
  truth = truth_centres(scenario, object_id)
  cameras = observations.groupby("t")["camera_id"].nunique()
  return pd.DataFrame([_ray_row(row, truth, trace, int(cameras[row.t]))
                       for row in observations.itertuples()])


def _ray_row(row, truth: pd.DataFrame, trace: Optional[EstimatorTrace], cameras: int) -> Dict[str, object]:
  """ray_table() row of one observation."""
  sample = _at(truth, row.t)
  centre = sample[["x", "y", "z"]].to_numpy(dtype=float) if sample is not None else _nan3()
  basis = ray_basis(row.ray)
  values: Dict[str, np.ndarray] = {
    "meas_err": basis @ (np.array([row.x, row.y, row.z]) - centre),
    "meas_sigma": _sigmas(basis, row.noise_cov[:3, :3]),
  }
  record = {"t": row.t, "camera_id": row.camera_id, "cameras": cameras, "depth_sigma": row.depth_sigma,
            "measured": False}
  step = _step_at(trace, row.t) if trace is not None else None
  if step is not None:
    record["measured"] = bool(trace.measured[step]) if trace.measured is not None else False
    values.update(_step_values(trace, step, basis, centre))
    record.update(_gains(trace, step, basis[0]))
  for quantity in QUANTITIES:
    for axis, value in zip(AXES, values.get(quantity, _nan3())):
      record[f"{quantity}_{axis}"] = float(value)
  return record


def _step_values(trace: EstimatorTrace, step: int, basis: np.ndarray,
                 centre: np.ndarray) -> Dict[str, np.ndarray]:
  states = position_states(trace)
  posterior = trace.state[step, states]
  posterior_cov = trace.covariance[step][np.ix_(states, states)]
  prior = trace.predicted_measurement[step, POSITION_ROWS]
  values = {
    "track_err": basis @ (posterior - centre),
    "posterior_sigma": _sigmas(basis, posterior_cov),
    "prior_err": basis @ (prior - centre),
    "shift": basis @ (posterior - prior),
  }
  if trace.predicted_state_measurement_cov is not None:
    prior_cov = trace.predicted_state_measurement_cov[step][np.ix_(POSITION_ROWS, POSITION_ROWS)]
    values["prior_sigma"] = _sigmas(basis, prior_cov)
    if trace.measurement_noise is not None and trace.measured[step]:
      noise = trace.measurement_noise[step][np.ix_(POSITION_ROWS, POSITION_ROWS)]
      values["fused_sigma"] = _sigmas(basis, noise)
      values["innovation"] = basis @ (trace.measurement[step, POSITION_ROWS] - prior)
      values["innovation_sigma"] = _sigmas(basis, prior_cov + noise)
  return values


def _gains(trace: EstimatorTrace, step: int, ray: np.ndarray) -> Dict[str, float]:
  states = position_states(trace)
  names = trace.motion_models or [str(index) for index in range(len(trace.models))]
  result = {}
  for name, model in zip(names, trace.models):
    gain = model.gain[step][np.ix_(states, POSITION_ROWS)]
    result[f"gain_{name}"] = float(ray @ gain @ ray)
  return result


def consistency(scenario: Scenario, track_id: str, object_id: Optional[str]) -> pd.DataFrame:
  """Per measured step: NIS of the fused position measurement and NEES of the position.

  NIS = ν^T (HPHt + R_f)^-1 ν over x, y, z; NEES = e^T P^-1 e with e = estimate - truth, over x,
  y, z (x, y where the truth has no z). Columns t, nis, nis_dof, nees, nees_dof; NaN where a value
  is missing.
  """
  trace = scenario.estimator.get(track_id)
  if not has_internals(trace) or trace.predicted_state_measurement_cov is None:
    return pd.DataFrame(columns=["t", "nis", "nis_dof", "nees", "nees_dof"])
  truth = truth_centres(scenario, object_id) if object_id is not None else pd.DataFrame()
  states = position_states(trace)
  rows = []
  for step in np.flatnonzero(trace.measured):
    innovation = trace.measurement[step, POSITION_ROWS] - trace.predicted_measurement[step, POSITION_ROWS]
    covariance = (trace.predicted_state_measurement_cov[step][np.ix_(POSITION_ROWS, POSITION_ROWS)]
                  + trace.measurement_noise[step][np.ix_(POSITION_ROWS, POSITION_ROWS)])
    record = {"t": trace.t[step], "nis": _normalized(innovation, covariance), "nis_dof": 3,
              "nees": math.nan, "nees_dof": math.nan}
    sample = _at(truth, trace.t[step]) if not truth.empty else None
    if sample is not None:
      centre = sample[["x", "y", "z"]].to_numpy(dtype=float)
      axes = [0, 1] if math.isnan(centre[2]) else [0, 1, 2]
      error = trace.state[step, states][axes] - centre[axes]
      covariance = trace.covariance[step][np.ix_([states[i] for i in axes], [states[i] for i in axes])]
      record.update(nees=_normalized(error, covariance), nees_dof=len(axes))
    rows.append(record)
  return pd.DataFrame(rows)


def _normalized(error: np.ndarray, covariance: np.ndarray) -> float:
  if not (np.all(np.isfinite(error)) and np.all(np.isfinite(covariance))):
    return math.nan
  try:
    return float(error @ np.linalg.solve(covariance, error))
  except np.linalg.LinAlgError:
    return math.nan


def single_camera_intervals(observations: pd.DataFrame) -> List[Tuple[float, float]]:
  """[start, end] time ranges of consecutive frames with exactly one camera measuring."""
  if observations.empty:
    return []
  counts = observations.groupby("t")["camera_id"].nunique().sort_index()
  intervals: List[Tuple[float, float]] = []
  start = None
  previous = None
  for t, count in counts.items():
    if count == 1 and start is None:
      start = t
    elif count != 1 and start is not None:
      intervals.append((start, previous))
      start = None
    previous = t
  if start is not None:
    intervals.append((start, previous))
  return intervals
