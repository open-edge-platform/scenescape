// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include "detail/truncnorm.hpp"

#include <cmath>
#include <limits>
#include <utility>

#include "xsf/normal_cdf.hpp"

namespace oc::detail {
namespace {

namespace xsf = oc::third_party::xsf;

constexpr double kLogSqrt2Pi = 0.9189385332046727;     // np.log(np.sqrt(2 * np.pi))
constexpr double kSinPi = 1.2246467991473532e-16;      // np.sin(np.pi): Im(exp(i·pi))
constexpr double kNaN = std::numeric_limits<double>::quiet_NaN();

/// log(e^p − e^q): the real part of SciPy's complex logsumexp([p, q + iπ]), i.e. NumPy's complex
/// log1p of (−e, e·sin π) with e = exp(q − p) after shifting by the larger real part.
double log_diff(double p, double q) noexcept {
    if (q > p) {
        std::swap(p, q);
    }
    if (q == -std::numeric_limits<double>::infinity()) {
        return p;
    }
    const double e = std::exp(q - p);
    return std::log(std::hypot(-e + 1.0, e * kSinPi)) + p;
}

/// The truncated PDF at a bound: exp(_norm_logpdf(x) − log_mass).
double bound_pdf(double x, double log_mass) noexcept {
    return std::exp((-(x * x) / 2.0 - kLogSqrt2Pi) - log_mass);
}

}  // namespace

double log_gauss_mass(double a, double b) noexcept {
    if (b <= 0) {  // left tail
        return log_diff(xsf::log_ndtr(b), xsf::log_ndtr(a));
    }
    if (a > 0) {  // right tail, by symmetry
        return log_diff(xsf::log_ndtr(-a), xsf::log_ndtr(-b));
    }
    return std::log1p(-xsf::ndtr(a) - xsf::ndtr(-b));  // central
}

MeanVar truncnorm_mv(double a, double b, double loc, double scale) noexcept {
    if (!(a < b && scale > 0 && loc == loc)) {  // rv_generic.stats argument check
        return {kNaN, kNaN};
    }
    // truncnorm._stats: zero-probability terms are dropped (avoids 0·inf at infinite bounds).
    const double log_mass = log_gauss_mass(a, b);
    const double p_a = bound_pdf(a, log_mass);
    const double p_b = bound_pdf(b, log_mass);
    const double mu = p_a - p_b;
    const double term_a = p_a != 0 ? p_a * (a - mu) : 0.0;
    const double term_b = p_b != 0 ? -p_b * (b - mu) : 0.0;
    const double mu2 = 1 + (term_a + term_b);
    return {mu * scale + loc, mu2 * scale * scale};
}

}  // namespace oc::detail
