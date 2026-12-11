# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests of the observation replay internals: loading and the per-ray analysis."""

import json
import math

import numpy as np
import pandas as pd
import pytest

from visualization import uncertainty
from visualization.scenario_data import load_scenario

MODELS = ["CV", "CA", "CTRV"]


def test_loads_estimator_internals_and_observations(observation_replay):
  scenario = load_scenario(observation_replay)
  trace = scenario.estimator["1"]
  steps = len(trace.t)

  assert scenario.footprint_z is True
  assert set(scenario.observations["camera_id"]) == {"cam_back_right", "cam_front_left"}
  assert scenario.observations["noise_cov"].iloc[0].shape == (7, 7)
  assert scenario.observations["ray"].iloc[0].shape == (3,)
  assert trace.measured.shape == (steps,) and trace.measured.all()
  assert trace.measurement.shape == (steps, 7)
  assert trace.measurement_noise.shape == (steps, 7, 7)
  assert len(trace.models) == len(MODELS)
  model = trace.models[0]
  assert model.gain.shape == (steps, 13, 7)
  assert model.prior_covariance.shape == (steps, 13, 13)
  # The update observed x, y, z and the size, not the yaw.
  assert np.isfinite(model.innovation[:, :6]).all()
  assert np.isnan(model.innovation[:, 6]).all() and np.isnan(model.gain[:, :, 6]).all()


def test_older_recordings_have_no_internals(recording):
  scenario = load_scenario(recording)

  assert scenario.observations.empty
  assert scenario.footprint_z is False
  trace = next(iter(scenario.estimator.values()))
  assert trace.measured is None and trace.models == []
  assert not uncertainty.has_internals(trace)


def test_ray_basis_is_orthonormal_and_right_handed():
  basis = uncertainty.ray_basis([3.0, 4.0, -2.0])

  np.testing.assert_allclose(basis @ basis.T, np.eye(3), atol=1e-12)
  assert np.linalg.det(basis) == pytest.approx(1.0)
  assert basis[1, 2] == 0.0  # across is horizontal
  np.testing.assert_allclose(uncertainty.ray_basis([0.0, 0.0, -1.0])[0], [0.0, 0.0, -1.0])


def test_chi2_band():
  low, high = uncertainty.chi2_band(3)

  assert low == pytest.approx(0.2158, abs=1e-4)
  assert high == pytest.approx(9.3484, abs=1e-4)


def test_single_camera_intervals():
  observations = pd.DataFrame({"t": [0.0, 0.0, 0.1, 0.2, 0.3, 0.3, 0.4],
                               "camera_id": ["a", "b", "a", "a", "a", "b", "b"]})

  assert uncertainty.single_camera_intervals(observations) == [(0.1, 0.2), (0.4, 0.4)]
  assert uncertainty.single_camera_intervals(observations.iloc[0:0]) == []


def test_truth_centres_raise_the_footprint(observation_replay):
  scenario = load_scenario(observation_replay)
  footprint = scenario.ground_truth.sort_values("t")["z"].to_numpy()

  centres = uncertainty.truth_centres(scenario, "0")

  # The ground truth has no size: half the measured height (1.7 m) is added.
  np.testing.assert_allclose(centres["z"].to_numpy(), footprint + 0.85)


def test_ray_table_in_each_camera_frame(observation_replay):
  scenario = load_scenario(observation_replay)

  table = uncertainty.ray_table(scenario, "1", "0")

  assert len(table) == len(scenario.observations)
  assert {f"gain_{model}" for model in MODELS} <= set(table.columns)
  front = table[table["camera_id"] == "cam_front_left"]
  # The single-camera depth is ~2.4 m short along the ray, inside its 2σ.
  assert (front["meas_err_along"] < -2.0).all()
  assert (front["meas_err_along"].abs() < 2 * front["meas_sigma_along"]).all()
  assert front["meas_sigma_along"].to_numpy() == pytest.approx(front["depth_sigma"].to_numpy(), rel=1e-3)
  single = front[front["cameras"] == 1]
  assert not single.empty
  assert single["fused_sigma_along"].to_numpy() == pytest.approx(single["meas_sigma_along"].to_numpy(),
                                                                 rel=1e-3)
  for model in MODELS:
    assert table[f"gain_{model}"].between(0.0, 1.0).all()
  # The shift is the posterior minus the prior.
  np.testing.assert_allclose(table["shift_along"], table["track_err_along"] - table["prior_err_along"],
                             atol=1e-9)


def test_consistency_per_measured_step(observation_replay):
  scenario = load_scenario(observation_replay)

  table = uncertainty.consistency(scenario, "1", "0")

  assert len(table) == len(scenario.estimator["1"].t)
  assert np.isfinite(table["nis"]).all() and (table["nis"] >= 0.0).all()
  assert (table["nis_dof"] == 3).all() and (table["nees_dof"] == 3).all()
  assert np.isfinite(table["nees"]).all()


def test_observations_belong_to_the_object_nearest_their_ray(observation_replay):
  path = observation_replay / "groundtruth.jsonl"
  frames = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
  for frame in frames:
    frame["objects"].append({"id": 9, "category": "person", "translation": [30.0, 30.0, 0.0]})
  path.write_text("".join(json.dumps(frame) + "\n" for frame in frames), encoding="utf-8")
  scenario = load_scenario(observation_replay)

  assert len(uncertainty.object_observations(scenario, "0")) == len(scenario.observations)
  assert uncertainty.object_observations(scenario, "9").empty
  assert not math.isnan(uncertainty.ray_table(scenario, "1", "0")["track_err_along"].iloc[0])
