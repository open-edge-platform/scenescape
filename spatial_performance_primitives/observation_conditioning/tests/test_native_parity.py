# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The native backend against the frozen baseline and against the reference (design §5.5, §5.9).

The corpus scenarios are compared with `mvp-original.ocb` (what the original MVP and Open3D
computed); seeded fuzz scenes are run through both backends side by side, including scaled
camera poses and peeled maps. The contract is in oc_corpus/parity.py.
"""

import sys
import warnings
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from oc_corpus import backends, baseline  # noqa: E402
from oc_corpus.capture import build_reasoner, evaluate_core  # noqa: E402
from oc_corpus.ocb import read_ocb  # noqa: E402
from oc_corpus.parity import (  # noqa: E402
  assert_condition_parity, assert_float32_parity)
from oc_corpus.scenarios import Scenario, look_at, observations, pinhole  # noqa: E402

native = backends.native()
Reference, _ = backends.reference()

ARRAYS, META = read_ocb(Path(__file__).resolve().parent / "data" / "mvp-original.ocb")
SCENARIOS = sorted(META["scenarios"])


def traced(reasoner, obs):
  """(depth, var, decisions, beta) of one debug generate() call."""
  reasoner.debug = True
  with warnings.catch_warnings(), np.errstate(all="ignore"):
    warnings.simplefilter("ignore")
    depth, var = reasoner.generate({key: value.copy() for key, value in obs.items()})
  return depth, var, reasoner.trace["decisions"], reasoner.trace.get("beta")


@pytest.mark.parametrize("name", SCENARIOS)
def test_native_matches_the_baseline(name):
  scenario = baseline.load_scenario(ARRAYS, META, name)
  stored = baseline.stored_results(ARRAYS, name)
  core = evaluate_core(scenario, native.AmodalReasoner)
  for key in ("map/t_hit", "map/normals", "query/t_hit", "query/normals", "cast/t_hit",
              "cast/normals"):
    assert core[key].shape == stored[key].shape, key
    assert_float32_parity(core[key], stored[key], f"{name}/{key}")
  assert core["out/depth"].dtype == core["out/var"].dtype == np.float64

  depth, var, decisions, beta = traced(build_reasoner(scenario, native.AmodalReasoner),
                                       scenario.observations)
  np.testing.assert_array_equal(depth, core["out/depth"])
  expected = {key[len("dec/"):]: value for key, value in stored.items() if key.startswith("dec/")}
  assert_condition_parity(depth, var, decisions, beta, stored["out/depth"], stored["out/var"],
                          expected, name)


def _fuzz_scenario(seed):
  """A random camera (some with a scaled pose, as the Observation Processor builds for a camera
  `scale`, some with a 3x4 K or two layers) over the corpus' mixed scene, with random objects."""
  rng = np.random.default_rng(3000 + seed)
  mesh = baseline.load_scenario(ARRAYS, META, "random_fuzz")
  eye = rng.uniform([-9.0, -5.0, 1.5], [-3.0, 5.0, 6.0])
  pose = look_at(eye, rng.uniform([1.0, -2.0, 0.0], [5.0, 2.0, 1.0]))
  if seed % 2:
    pose = pose @ np.diag([*rng.uniform(0.5, 2.0, 3), 1.0])
  width, height = (int(v) for v in rng.integers(48, 160, 2))
  k = pinhole(width, height, rng.uniform(0.6, 1.4) * width)
  if seed % 3 == 2:
    k = np.hstack((k, np.zeros((3, 1))))
  n = 160
  centroids = np.column_stack((rng.uniform(-1.0, 7.5, n), rng.uniform(-5.0, 5.0, n),
                               rng.uniform(0.2, 3.0, n)))
  obs = observations(eye, centroids, sigma_d=rng.uniform(0.05, 1.0, n),
                     sigma_h=rng.uniform(0.02, 0.3, n), sigma_v=rng.uniform(0.02, 0.4, n),
                     band=rng.uniform(0.1, 2.5, n), rotate=True, rng=rng)
  return Scenario(f"fuzz_{seed}", "seeded fuzz", mesh.vertices, mesh.indices, k, pose, width,
                  height, obs, num_layers=1 + seed % 2, seed=seed)


@pytest.mark.parametrize("seed", range(8))
def test_native_matches_the_reference_on_fuzzed_scenes(seed):
  scenario = _fuzz_scenario(seed)
  reference = build_reasoner(scenario, Reference)
  candidate = build_reasoner(scenario, native.AmodalReasoner)
  assert_float32_parity(candidate.depth_map.t_hit_map, reference.depth_map.t_hit_map, "t_hit map")
  assert_float32_parity(candidate.depth_map.normal_map, reference.depth_map.normal_map,
                        "normal map")
  expected_depth, expected_var, expected, _ = traced(reference, scenario.observations)
  depth, var, decisions, beta = traced(candidate, scenario.observations)
  assert_condition_parity(depth, var, decisions, beta, expected_depth, expected_var, expected,
                          scenario.name)
  # The scenes reach the interesting branches, not only passthrough.
  assert np.count_nonzero(decisions["flags"] & native.DECISION_FLAGS["UPDATED"]) > 10
