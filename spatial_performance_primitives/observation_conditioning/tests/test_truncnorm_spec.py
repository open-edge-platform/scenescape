# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The truncated-normal specification for the C++ port reproduces SciPy (design §5.5).

The grid matches the WP 4.4 fixture (tests/tools/generate_truncnorm_grid.py): both bounds over
+-inf, the tails to |x| = 1e3 and the central region. The second test documents I13: SciPy's
variance (and so the MVP's) loses accuracy for beta far below 0.
"""

import math
import sys
import warnings
from pathlib import Path

import numpy as np
import pytest
from scipy.stats import truncnorm

sys.path.insert(0, str(Path(__file__).resolve().parent))

from oc_corpus.truncnorm_spec import exact_upper_truncated_var, truncnorm_mv  # noqa: E402

BOUNDS = (-math.inf, -1e3, -300.0, -100.0, -40.0, -20.0, -12.0, -8.0, -6.0, -4.0, -3.0, -2.0,
          -1.5, -1.0, -0.5, -1e-3, 0.0, 1e-3, 0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0, 12.0,
          20.0, 40.0, 100.0, 300.0, 1e3, math.inf)


def grid():
  """(a, b) pairs with a < b, plus the invalid a >= b diagonal and a few loc/scale cases."""
  pairs = [(a, b) for a in BOUNDS for b in BOUNDS if a < b]
  rng = np.random.default_rng(4)
  pairs += [tuple(sorted(rng.uniform(-30, 30, 2))) for _ in range(500)]
  pairs += [(a, a + w) for a in (-50.0, -5.0, 0.3, 7.0) for w in (1e-9, 1e-6, 1e-3)]
  return pairs


def scipy_mv(a, b, loc=0.0, scale=1.0):
  with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    mean, var = truncnorm.stats(a, b, loc=loc, scale=scale, moments="mv")
  return float(mean), float(var)


@pytest.mark.parametrize("loc, scale", [(0.0, 1.0), (12.5, 0.3), (-3.0, 7.0)])
def test_spec_matches_scipy_on_the_grid(loc, scale):
  for a, b in grid():
    expected = scipy_mv(a, b, loc, scale)
    actual = truncnorm_mv(a, b, loc, scale)
    for got, want in zip(actual, expected):
      if math.isnan(want):
        assert math.isnan(got), (a, b)
        continue
      rel = abs(got - want) / max(abs(want), 1e-300)
      assert rel <= 1e-12, (a, b, loc, scale, got, want)


def test_invalid_arguments_give_nan_like_scipy():
  for a, b, loc, scale in ((1.0, 1.0, 0.0, 1.0), (2.0, 1.0, 0.0, 1.0), (0.0, 1.0, 0.0, 0.0),
                           (0.0, 1.0, 0.0, -1.0), (0.0, 1.0, math.nan, 1.0),
                           (math.nan, 1.0, 0.0, 1.0)):
    assert all(math.isnan(x) for x in truncnorm_mv(a, b, loc, scale))
    assert all(math.isnan(x) for x in scipy_mv(a, b, loc, scale))


def test_scipy_variance_loses_accuracy_far_in_the_upper_tail():
  """I13: the MVP's update inherits this; at beta = -1000 SciPy's variance is negative."""
  errors = {}
  for beta in (-8.0, -20.0, -100.0, -300.0):
    exact = exact_upper_truncated_var(beta)
    errors[beta] = abs(scipy_mv(-math.inf, beta)[1] - exact) / exact
  assert errors[-8.0] < 1e-9
  assert errors[-20.0] < 1e-7
  assert errors[-100.0] > 1e-6
  assert errors[-300.0] > 1e-2
  assert scipy_mv(-math.inf, -1e3)[1] < 0
  assert exact_upper_truncated_var(-1e3) == pytest.approx(1e-6, rel=1e-4)
