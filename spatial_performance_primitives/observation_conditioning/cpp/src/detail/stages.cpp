// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include "detail/stages.hpp"

#include <algorithm>
#include <array>
#include <cmath>

#include "detail/truncnorm.hpp"
#include "observation_conditioning/constants.hpp"

namespace oc::detail {
namespace {

namespace c = oc::constants;

/// i-th of n points of np.linspace(0, 1, n): i·(1/(n−1)), with the endpoint forced to 1.
constexpr double linspace01(size_t i, size_t n) noexcept {
    return i + 1 == n ? 1.0 : static_cast<double>(i) * (1.0 / static_cast<double>(n - 1));
}

/// (1 − s)·a + s·b, as the MVP's broadcast interpolation.
Vec3d lerp(const Vec3d& a, const Vec3d& b, double s) noexcept { return (1.0 - s) * a + s * b; }

/// e_h about which the angle is measured: up × r, or up × X when r ∥ up.
Vec3d horizontal_axis(const Vec3d& up, const Vec3d& ray) noexcept {
    Vec3d axis = cross(up, ray);
    if (norm(axis) < c::DEGENERATE_CROSS_TOL) {
        axis = cross(up, Vec3d{1.0, 0.0, 0.0});
    }
    return normalized(axis);
}

}  // namespace

double pairwise_sum(std::span<const double> values) noexcept {
    // numpy/_core/src/umath/loops_utils.h.src pairwise_sum, below PW_BLOCKSIZE (128); the reduce
    // starts from the identity 0.
    const size_t n = values.size();
    double result = 0.0;
    if (n < 8) {
        for (const double v : values) {
            result += v;
        }
        return 0.0 + result;
    }
    std::array<double, 8> r{};
    std::copy_n(values.begin(), 8, r.begin());
    size_t i = 8;
    for (; i < n - (n % 8); i += 8) {
        for (size_t j = 0; j < 8; ++j) {
            r[j] += values[i + j];
        }
    }
    result = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
    for (; i < n; ++i) {
        result += values[i];
    }
    return 0.0 + result;
}

RayFrame ray_frame(const Vec3f& ray, const Vec3d& up) noexcept {
    const Vec3d e1 = cast<double>(ray / norm(ray));  // float32, as gaus_rays['ray'] / norm(...)
    Vec3d axis = cross(e1, up);
    if (norm(axis) < c::DEGENERATE_CROSS_TOL) {
        axis = cross(e1, Vec3d{1.0, 0.0, 0.0});
    }
    const Vec3d e2 = normalized(axis);
    return {e1, e2, cross(e1, e2)};
}

Vec3d frame_variances(const RayFrame& frame, std::span<const float, 9> sigma) noexcept {
    // (frame.mT @ Sigma) @ frame, diagonal only.
    std::array<double, 9> s{};
    std::copy(sigma.begin(), sigma.end(), s.begin());
    const std::array<const Vec3d*, 3> axes = {&frame.e1, &frame.e2, &frame.e3};
    Vec3d diagonal{};
    for (size_t j = 0; j < 3; ++j) {
        const Vec3d& e = *axes[j];
        Vec3d row{};  // (Fᵀ Σ)[j, :]
        for (size_t l = 0; l < 3; ++l) {
            row[l] = (e[0] * s[l] + e[1] * s[3 + l]) + e[2] * s[6 + l];
        }
        diagonal[j] = dot(row, e);
    }
    return diagonal;
}

bool free_3d(double lower_at, double lower_over, float depth_hi) noexcept {
    return lower_at > depth_hi && lower_over > depth_hi;
}

double naive_occlusion(double sigma_d_sq, double lower_at, double lower_over, float depth_est,
                       bool free3d) noexcept {
    const double threshold = std::sqrt(sigma_d_sq) * c::OCC_SIGMA_FRAC;
    const double closer_than_expected = depth_est - lower_at > threshold ? lower_at : kNaN;
    const double jumps_too_far = lower_over - lower_at > threshold ? lower_over : kNaN;
    return free3d ? kNaN : std::fmin(closer_than_expected, jumps_too_far);  // fmin skips NaN
}

double signed_wall_angle(const Vec3d& normal, const Vec3d& ray, const Vec3d& up) noexcept {
    const Vec3d n = normalized(normal);
    const Vec3d e_h = horizontal_axis(up, ray);
    return std::atan2(dot(cross(up, n), e_h), dot(n, up)) * kRadToDeg;
}

Spectrum wall_spectrum(const MapLookup& lookup, const Vec3d& origin, const Vec3d& centroid,
                       const Vec3d& top, const Vec3d& up) noexcept {
    constexpr size_t kRays = c::SPECTRUM_SAMPLES;
    std::array<double, kRays> t_hit{};
    std::array<double, kRays> height{};
    std::array<bool, kRays> finite{};
    std::array<bool, kRays> vertical{};
    double nearest_vertical = kInf;
    for (size_t i = 0; i < kRays; ++i) {
        const Vec3d target = lerp(centroid, top, linspace01(i, kRays));
        const Vec3d dir = normalized(target - origin);
        const MapSample hit = lookup(target);
        t_hit[i] = hit.t;
        finite[i] = std::isfinite(hit.t);
        // Unsigned angle of the hit normal to world-up; NaN normals (misses) stay NaN.
        const double angle = std::acos(std::clamp(std::abs(dot(hit.normal, up)), 0.0, 1.0)) * kRadToDeg;
        vertical[i] = angle >= c::VERT_BAND_LOW_DEG && finite[i];
        if (vertical[i]) {
            nearest_vertical = std::min(nearest_vertical, hit.t);
        }
        const double t_safe = finite[i] ? hit.t : 0.0;  // avoid inf·0 on misses
        height[i] = dot(origin + t_safe * dir, up);
    }
    // Rising horizontal supports: a non-vertical hit higher than the previous one by > 0.1 m.
    std::array<double, kRays> rising_t{};
    size_t supports = 0;
    for (size_t i = 1; i < kRays; ++i) {
        const double rise = height[i] - height[i - 1];
        if (!vertical[i] && finite[i] && finite[i - 1] && height[i] > height[i - 1] &&
            rise > c::SPECTRUM_MIN_RISE_M) {
            rising_t[i] = t_hit[i];
            ++supports;
        }
    }
    const bool any_vertical = std::any_of(vertical.begin(), vertical.end(), [](bool v) { return v; });
    const double mean_support =
        supports > 0 ? pairwise_sum(rising_t) / static_cast<double>(supports) : kNaN;
    return {any_vertical || supports > 0, std::isfinite(nearest_vertical) ? nearest_vertical : mean_support};
}

Column total_occlusion(const MapLookup& lookup, const Vec3d& lower, const Vec3d& top) noexcept {
    constexpr size_t kTargets = c::TOTAL_OCC_SAMPLES;
    const Vec3d& camera = lookup.camera().origin;
    size_t blocked = 0;
    double nearest = kInf;
    for (size_t i = 0; i < kTargets; ++i) {
        const Vec3d target = lerp(lower, top, linspace01(i, kTargets));
        const double t = lookup(target).t;
        if (std::isfinite(t) && t < norm(target - camera) - c::TOTAL_OCC_BLOCK_MARGIN_M) {
            ++blocked;
            nearest = std::min(nearest, t);
        }
    }
    const double fraction = static_cast<double>(blocked) / static_cast<double>(kTargets);
    return {fraction, nearest, fraction >= c::TOTAL_OCC_FRACTION};
}

DepthUpdate update_depth(float depth_est, double sigma_d_sq, double occlusion, double wall,
                         bool free3d) noexcept {
    const double prior = depth_est;
    const bool occluded = std::isfinite(occlusion);
    const bool wall_present = std::isfinite(wall);
    // A wall within the margin of the occluder is the occluder's own face, not a backing.
    const bool dropped = occluded && wall_present && wall <= occlusion + c::WALL_OCCLUDER_MARGIN_M;
    const bool walled = wall_present && !dropped;
    const bool updated = !free3d && (occluded || walled);

    // Adaptive inflation from the part of the occluder innovation the prior cannot explain.
    const double occluder = occluded ? occlusion : prior;
    const double innovation = prior - occluder;
    const double inflation =
        occluded ? np_maximum(0.0, innovation * innovation - (sigma_d_sq + c::OCC_RESIDUAL_R)) / c::ADAPTIVE_DAMPING_K
                 : 0.0;
    const double var_pre = sigma_d_sq + inflation;
    const double sigma_pre = std::sqrt(var_pre);
    const double lower = occluded ? occluder : -kInf;
    const double upper = walled ? wall : kInf;
    const double beta = (upper - prior) / sigma_pre;
    const bool empty = lower >= upper;

    const auto flags = static_cast<uint16_t>((occluded ? OCCLUDED : 0) | (dropped ? WALL_DROPPED : 0) |
                                             (empty && updated ? EMPTY_INTERVAL : 0) | (updated ? UPDATED : 0));
    if (!updated) {
        return {{prior, sigma_d_sq}, flags, beta};
    }
    return {truncated_moments(prior, var_pre, lower, upper), flags, beta};
}

ConditionedDepth truncated_moments(double prior, double var_pre, double lower, double upper) noexcept {
    if (lower >= upper) {
        return {0.5 * (lower + upper), np_maximum(var_pre, 0.0)};
    }
    const double sigma_pre = std::sqrt(var_pre);
    const MeanVar moments = truncnorm_mv((lower - prior) / sigma_pre, (upper - prior) / sigma_pre, prior, sigma_pre);
    return {moments.mean, np_maximum(moments.var, 0.0)};
}

}  // namespace oc::detail
