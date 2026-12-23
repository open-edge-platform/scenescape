# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Executable specification of the C++ `detail::truncnorm_mv` (design §5.5).

This is `scipy.stats.truncnorm.stats(a, b, loc=loc, scale=scale, moments="mv")` (SciPy 1.17),
restated in real scalar arithmetic in SciPy's operation order, so the C++ port can mirror it line
by line:

- `rv_generic.stats`: NaN unless `a < b`, `scale > 0` and `loc == loc`; the mean is
  `mu * scale + loc` and the variance `(mu2 * scale) * scale`.
- `truncnorm._stats`: `pA`, `pB` are the truncated PDF at the bounds, `mu = pA - pB`, and
  `mu2 = 1 + (pA * (a - mu) + (-pB) * (b - mu))`, where a term whose probability is 0 is 0.
- `_log_gauss_mass`: left case `b <= 0`, right case `a > 0` (by symmetry), else the central
  case `log1p(-ndtr(a) - ndtr(-b))`.
- `_log_diff(p, q)`: SciPy's complex `logsumexp([p, q + pi*1j])`. Its real part is
  `log(hypot(1 - e, e * sin(pi))) + p` with `e = exp(q - p)` (NumPy's complex log1p).
- `log_ndtr(x)` (xsf/Faddeeva): `log(erfcx(-x/sqrt2) / 2) - x*x/2` for `x < -1`, otherwise
  `log1p(-erfc(x/sqrt2) / 2)`. It needs no asymptotic series.

The primitives `erfcx`, `erfc` and `ndtr` come from `scipy.special` here. The C++ port needs the
same ones: the Faddeeva `erfcx` (MIT, the code SciPy compiles) and Cephes `ndtr`. Replacing
`erfcx` by `log(std::erfc(...))` plus an asymptotic series moves the variance off SciPy by 3e-11
at beta = -8 and 3e-7 at beta = -40, because the variance is ill-conditioned in the tail (I13).
"""

import math

import numpy as np
import scipy.special as sc

LOG_SQRT_2PI = float(np.log(np.sqrt(2 * np.pi)))   # SciPy _norm_pdf_logC
SIN_PI = float(np.sin(np.pi))                      # imaginary part of exp(i*pi) in _log_diff
SQRT1_2 = math.sqrt(0.5)


def log_ndtr(x):
  if x == -math.inf:
    return -math.inf
  t = x * SQRT1_2
  if x < -1.0:
    return math.log(float(sc.erfcx(-t)) / 2) - t * t
  return math.log1p(-float(sc.erfc(t)) / 2)


def log_diff(p, q):
  """log(exp(p) - exp(q)) as the real part of SciPy's complex logsumexp."""
  if q > p:           # logsumexp shifts by the element with the larger real part
    p, q = q, p
  if q == -math.inf:
    return p
  e = math.exp(q - p)
  return math.log(math.hypot(-e + 1.0, e * SIN_PI)) + p


def log_gauss_mass(a, b):
  if b <= 0:
    return log_diff(log_ndtr(b), log_ndtr(a))
  if a > 0:
    return log_diff(log_ndtr(-a), log_ndtr(-b))
  return math.log1p(-float(sc.ndtr(a)) - float(sc.ndtr(-b)))


def _pdf(x, log_mass):
  return math.exp((-(x * x) / 2.0 - LOG_SQRT_2PI) - log_mass)


def truncnorm_mv(a, b, loc=0.0, scale=1.0):
  """(mean, variance) of N(loc, scale^2) truncated to [loc + a*scale, loc + b*scale]."""
  if not (a < b and scale > 0 and loc == loc):
    return math.nan, math.nan
  log_mass = log_gauss_mass(a, b)
  p_a, p_b = _pdf(a, log_mass), _pdf(b, log_mass)
  mu = p_a - p_b
  term_a = p_a * (a - mu) if p_a != 0 else 0.0
  term_b = -p_b * (b - mu) if p_b != 0 else 0.0
  mu2 = 1 + (term_a + term_b)
  return mu * scale + loc, mu2 * scale * scale


def exact_upper_truncated_var(b, digits=60):
  """Variance of N(0, 1) truncated to (-inf, b], b < -3, to `digits` digits (I13 oracle).

  Uses the Laplace continued fraction of the Mills ratio R(u) = Q(u)/phi(u), u = -b:
  with h = 1/R(u) the variance is 1 + u*h - h*h, evaluated in decimal arithmetic.
  """
  from decimal import Decimal, getcontext
  getcontext().prec = digits
  u = Decimal(-b)
  f = u
  for k in range(4000, 0, -1):
    f = u + Decimal(k) / f
  h = f                                   # 1/R(u)
  return float(1 + u * h - h * h)
