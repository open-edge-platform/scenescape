// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

namespace oc::detail {

struct MeanVar {
    double mean;
    double var;
};

/// Mean and variance of N(loc, scale²) truncated to [loc + a·scale, loc + b·scale]:
/// `scipy.stats.truncnorm.stats(a, b, loc, scale, moments="mv")` (SciPy 1.17) operation by
/// operation, with SciPy's own primitives (third_party/xsf). NaN unless a < b, scale > 0 and
/// loc is not NaN. The executable specification is tests/oc_corpus/truncnorm_spec.py.
MeanVar truncnorm_mv(double a, double b, double loc, double scale) noexcept;

/// log(Φ(b) − Φ(a)) for a < b, as scipy.stats._continuous_distns._log_gauss_mass.
double log_gauss_mass(double a, double b) noexcept;

}  // namespace oc::detail
