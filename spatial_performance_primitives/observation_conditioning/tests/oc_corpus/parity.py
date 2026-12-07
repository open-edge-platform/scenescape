# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The parity contract between the native backend and the reference (design §5.5).

Per-object decisions must be identical. Given identical decisions, depth and variance agree
within RTOL / ATOL; the variance only where the truncation bound beta >= ILL_CONDITIONED_BETA,
below which SciPy's own formula is ill-conditioned (plan I13). Map values (float32) agree within
MAX_ULP, with at least EXACT_FRACTION of them exactly equal.
"""

import numpy as np

RTOL = 1e-6
ATOL = 1e-9
ILL_CONDITIONED_BETA = -100.0
MAX_ULP = 4
EXACT_FRACTION = 0.9999
TRACE_VALUES = ("signed_angle", "total_occ_fraction", "occlusion_pre", "wall_pre",
                "occlusion_post", "wall_post")


def ulp_distance(actual, expected):
  """Float32 ULPs between two arrays; equal infinities and two NaNs are 0 apart."""
  def ordered(values):
    bits = np.ascontiguousarray(values, dtype=np.float32).view(np.int32).astype(np.int64)
    return np.where(bits < 0, np.int64(-2**31) - bits, bits)
  actual, expected = np.asarray(actual, np.float32), np.asarray(expected, np.float32)
  assert actual.shape == expected.shape
  distance = np.abs(ordered(actual) - ordered(expected))
  both_nan = np.isnan(actual) & np.isnan(expected)
  return np.where(both_nan, 0, np.where(np.isnan(actual) | np.isnan(expected), 2**32, distance))


def assert_float32_parity(actual, expected, label):
  distance = ulp_distance(actual, expected)
  if distance.size == 0:
    return
  assert distance.max() <= MAX_ULP, f"{label}: {distance.max()} ULP"
  exact = np.mean(distance == 0)
  assert exact >= EXACT_FRACTION, f"{label}: only {exact:.6f} exactly equal"


def assert_close(actual, expected, label):
  np.testing.assert_allclose(actual, expected, rtol=RTOL, atol=ATOL, equal_nan=True, err_msg=label)


def assert_condition_parity(depth, var, decisions, beta, expected_depth, expected_var,
                            expected_decisions, label):
  """Native (depth, var, trace["decisions"], trace["beta"]) against reference results."""
  np.testing.assert_array_equal(decisions["flags"], expected_decisions["flags"],
                                err_msg=f"{label}: decision flags")
  assert_close(depth, expected_depth, f"{label}: depth")
  gated = ~(np.asarray(beta) < ILL_CONDITIONED_BETA)  # NaN beta (no update) is compared too
  assert_close(np.asarray(var)[gated], np.asarray(expected_var)[gated], f"{label}: variance")
  for key in TRACE_VALUES:
    assert_close(decisions[key], expected_decisions[key], f"{label}: {key}")
