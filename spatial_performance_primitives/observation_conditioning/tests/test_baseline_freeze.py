# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The frozen baseline of the original MVP and the scenario corpus behind it.

`tests/data/mvp-original.ocb` records what the original MVP (commit 5cc7f08a8) computes on
the scenario corpus. These tests check that the corpus still produces the recorded inputs,
that every decision branch is reached, and that the current Python reference (the cleaned MVP;
whichever backend is selected) still reproduces the recorded outputs. The native backend is
checked against the same baseline by test_native_parity.py.

OC_BASELINE_STRICT=1 (set by `make test-in-container`) demands bit-identical floats. The MVP's
float64 results depend on the OpenBLAS kernel and NumPy's SIMD dispatch, which differ by CPU, so
strict mode needs the reference-numerics settings (`make test-python` applies them; see the
package Makefile). Without strict mode a tolerance absorbs those differences: they are ULPs,
except where the truncated-normal variance is ill-conditioned (beta far below 0, plan I13).
"""

import os
import sys
import warnings
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from observation_conditioning.amodal_reasoner import AmodalReasoner  # noqa: E402
from oc_corpus import baseline  # noqa: E402
from oc_corpus.capture import (  # noqa: E402
  capture_decisions, evaluate_core, native_decisions, reached_flags)
from oc_corpus.legacy import BACKUPS, load_legacy  # noqa: E402
from oc_corpus.ocb import read_ocb, write_ocb  # noqa: E402
from oc_corpus.scenarios import FLAGS, build_corpus  # noqa: E402

BASELINE = Path(__file__).resolve().parent / "data" / "mvp-original.ocb"
STRICT = os.getenv("OC_BASELINE_STRICT") == "1"
# Non-strict float64 tolerance. A non-FMA OpenBLAS kernel moves `out/var` by up to 2.6e-10
# relative on the corpus (truncation bound beta = -22, see plan I13); 1e-9 keeps a margin.
RTOL_F64 = 1e-9

ARRAYS, META = read_ocb(BASELINE)
SCENARIOS = sorted(META["scenarios"])


def assert_same(actual, expected, label):
  actual, expected = np.asarray(actual), np.asarray(expected)
  assert actual.shape == expected.shape, label
  if actual.dtype.kind != "f" or STRICT:
    np.testing.assert_array_equal(actual, expected, err_msg=label)
    return
  rtol = RTOL_F64 if actual.dtype == np.float64 else 1e-6
  np.testing.assert_array_equal(np.isnan(actual), np.isnan(expected), err_msg=label)
  np.testing.assert_array_equal(np.isinf(actual), np.isinf(expected), err_msg=label)
  np.testing.assert_allclose(actual, expected, rtol=rtol, atol=1e-30, err_msg=label)


def test_strict_mode_runs_with_reference_numerics():
  if not STRICT:
    pytest.skip("tolerant mode")
  missing = baseline.reference_numerics_missing()
  assert not missing, f"OC_BASELINE_STRICT=1 needs {missing}; run `make test-python`"


def test_ocb_roundtrip_is_exact_and_deterministic(tmp_path):
  arrays = {"a": np.arange(12, dtype=np.float32).reshape(3, 4), "b": np.array([1, 2], np.uint16),
            "c/d": np.zeros((0, 3), dtype=np.float64)}
  first, second = tmp_path / "one.ocb", tmp_path / "two.ocb"
  write_ocb(first, arrays, {"k": [1, 2]})
  write_ocb(second, dict(reversed(list(arrays.items()))), {"k": [1, 2]})
  assert first.read_bytes() == second.read_bytes()
  read, meta = read_ocb(first)
  assert meta == {"k": [1, 2]}
  assert set(read) == set(arrays)
  for key, value in arrays.items():
    np.testing.assert_array_equal(read[key], value)
    assert read[key].dtype == value.dtype


def test_baseline_records_its_provenance():
  assert META["kind"] == "mvp-original"
  assert META["source"]["commit"] == baseline.ORIGINAL_COMMIT
  assert set(META["source"]["files"]) == set(baseline.ORIGINAL_SOURCES)
  for path, digest in META["source"]["files"].items():
    original = baseline.git_show(baseline.ORIGINAL_COMMIT, path)
    if original is None:
      pytest.skip("original commit is not available in this checkout")
    assert baseline.sha256(original) == digest, path


def test_every_decision_branch_is_covered_by_the_corpus():
  reached = {flag for info in META["scenarios"].values() for flag in info["reached"]}
  assert reached == set(FLAGS) - set(META["unreachable_flags"])
  for name, info in META["scenarios"].items():
    assert set(info["expect"]) <= set(info["reached"]), name
    flags = ARRAYS[f"s/{name}/dec/flags"]
    assert reached_flags(flags) == info["reached"], name


def test_corpus_still_produces_the_recorded_inputs():
  for name, scenario in build_corpus(include_terrain=False).items():
    stored = baseline.load_scenario(ARRAYS, META, name)
    np.testing.assert_array_equal(scenario.vertices, stored.vertices, err_msg=name)
    np.testing.assert_array_equal(scenario.indices, stored.indices, err_msg=name)
    np.testing.assert_array_equal(scenario.K, stored.K, err_msg=name)
    np.testing.assert_array_equal(scenario.pose, stored.pose, err_msg=name)
    for key, value in scenario.observations.items():
      assert value.dtype == stored.observations[key].dtype, (name, key)
      np.testing.assert_array_equal(value, stored.observations[key], err_msg=f"{name}/{key}")


@pytest.mark.parametrize("name", SCENARIOS)
def test_current_implementation_reproduces_the_original_outputs(name):
  scenario = baseline.load_scenario(ARRAYS, META, name)
  stored = baseline.stored_results(ARRAYS, name)
  with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    core = evaluate_core(scenario, AmodalReasoner)
    decisions = capture_decisions(scenario, AmodalReasoner)
  for key, value in core.items():
    assert_same(value, stored[key], f"{name}/{key}")
  for key, value in decisions.items():
    if not key.startswith("dec/_"):
      assert_same(value, stored[key], f"{name}/{key}")


@pytest.mark.parametrize("name", SCENARIOS)
def test_native_decision_trace_matches_the_recorded_decisions(name):
  """The reference's own `trace["decisions"]` equals what the original's stages implied."""
  scenario = baseline.load_scenario(ARRAYS, META, name)
  stored = baseline.stored_results(ARRAYS, name)
  with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    decisions = native_decisions(scenario, AmodalReasoner)
  assert set(decisions) == {key for key in stored if key.startswith("dec/")}
  for key, value in decisions.items():
    assert_same(value, stored[key], f"{name}/{key}")


def test_decision_flag_bits_match_the_corpus():
  from observation_conditioning.amodal_reasoner import DECISION_FLAGS
  assert DECISION_FLAGS == FLAGS == META["flags"]


def test_legacy_backups_are_the_original_files():
  recorded = META["source"]["files"]
  for backup in BACKUPS:
    key = f"spatial_performance_primitives/observation_conditioning/{backup.name[:-len('.backup')]}"
    assert baseline.sha256(backup.read_bytes()) == recorded[key], backup.name


@pytest.mark.parametrize("name", SCENARIOS)
def test_legacy_backups_reproduce_the_original_outputs(name):
  """The `*.py.backup` copies run side by side with the current package."""
  legacy = load_legacy()
  assert legacy.AmodalReasoner is not AmodalReasoner
  scenario = baseline.load_scenario(ARRAYS, META, name)
  stored = baseline.stored_results(ARRAYS, name)
  with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    core = evaluate_core(scenario, legacy.AmodalReasoner)
    decisions = capture_decisions(scenario, legacy.AmodalReasoner)
  for key, value in core.items():
    assert_same(value, stored[key], f"{name}/{key}")
  for key, value in decisions.items():
    if not key.startswith("dec/_"):
      assert_same(value, stored[key], f"{name}/{key}")


def test_mesh_builder_winding():
  """Open3D's Ng is the CCW normal, so MeshBuilder surfaces face away from `normal`."""
  import open3d as o3d
  from oc_corpus.scenarios import MeshBuilder
  builder = MeshBuilder()
  builder.floor(normal_up=True)
  vertices, indices = builder.result()
  scene = o3d.t.geometry.RaycastingScene()
  scene.add_triangles(o3d.core.Tensor(vertices), o3d.core.Tensor(indices))
  ray = o3d.core.Tensor(np.array([[0.3, 0.2, 5.0, 0.0, 0.0, -1.0]], dtype=np.float32))
  normal = scene.cast_rays(ray)["primitive_normals"].numpy()[0]
  np.testing.assert_allclose(normal, [0.0, 0.0, -1.0], atol=1e-6)
