// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include <cstdint>
#include <span>

#include "detail/map_lookup.hpp"
#include "detail/vec3.hpp"
#include "observation_conditioning/types.hpp"

// The cleaned MVP pipeline (`AmodalReasoner.generate`) for one object, one function per MVP
// stage, in the MVP's evaluation order and precision (design §5.4, §5.5).
namespace oc::detail {

inline constexpr double kRadToDeg = 180.0 / 3.141592653589793238462643383279502884;  // np.degrees

/// NumPy's pairwise summation (add.reduce of a contiguous row), for n ≤ 128.
double pairwise_sum(std::span<const double> values) noexcept;

/// Orthonormal ray frame [r, e_h, e_v] (`_build_orthonorm_frame`); r is normalized in float32.
struct RayFrame {
    Vec3d e1;  ///< unit ray
    Vec3d e2;  ///< horizontal: r × up, or r × X when r ∥ up
    Vec3d e3;  ///< r × e_h (arbitrary sign)
};
RayFrame ray_frame(const Vec3f& ray, const Vec3d& up) noexcept;

/// Diagonal of Λ = Fᵀ Σ F (`_deconstruct_cov`): (σ_d², σ_h², σ_v²). `sigma` is row-major 3×3.
Vec3d frame_variances(const RayFrame& frame, std::span<const float, 9> sigma) noexcept;

/// FREE_3D (`_get_free_3d_mask`): the lower probe misses or lies beyond depth_hi at 2σ and 2.1σ.
bool free_3d(double lower_at, double lower_over, float depth_hi) noexcept;

/// Naive occluder depth (`_get_occlusion_depth`); NaN (or inf) when there is none.
double naive_occlusion(double sigma_d_sq, double lower_at, double lower_over, float depth_est,
                       bool free3d) noexcept;

/// Signed angle (deg) of a hit normal to world-up about e_h (`_signed_wall_angle`).
double signed_wall_angle(const Vec3d& normal, const Vec3d& ray, const Vec3d& up) noexcept;

/// Centroid → top ray fan (`_wall_spectrum`).
struct Spectrum {
    bool wall;     ///< a vertical hit or a rising support
    double depth;  ///< nearest vertical hit, else the mean rising-support range (NaN if none)
};
Spectrum wall_spectrum(const MapLookup& lookup, const Vec3d& origin, const Vec3d& centroid,
                       const Vec3d& top, const Vec3d& up) noexcept;

/// Lower → top column test (`_total_occlusion`).
struct Column {
    double fraction;  ///< blocked fraction of the targets
    double nearest;   ///< nearest blocker range (inf if none)
    bool total;       ///< fraction ≥ TOTAL_OCC_FRACTION
};
Column total_occlusion(const MapLookup& lookup, const Vec3d& lower, const Vec3d& top) noexcept;

/// Moments of N(prior, var_pre) truncated to [lower, upper]. Crossed bounds (lower ≥ upper) fall
/// back to their midpoint with var_pre, the MVP's guard; update_depth never produces them (the
/// wall-drop margin keeps lower < upper), so this is unit-tested directly (implementation.md §7).
ConditionedDepth truncated_moments(double prior, double var_pre, double lower, double upper) noexcept;

/// Moment-matched re-bounding of the depth Gaussian (`_update_depth_gaussian`).
struct DepthUpdate {
    ConditionedDepth depth;
    uint16_t flags;  ///< OCCLUDED, WALL_DROPPED, EMPTY_INTERVAL, UPDATED
    double beta;     ///< standardized upper bound (inf without a wall)
};
DepthUpdate update_depth(float depth_est, double sigma_d_sq, double occlusion, double wall,
                         bool free3d) noexcept;

}  // namespace oc::detail
