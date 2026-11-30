// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <optional>

#include "detail/vec3.hpp"
#include "observation_conditioning/types.hpp"

namespace oc::detail {

/// A validated camera with both inverses: everything the bake and the lookups need.
struct CameraGeometry {
    std::array<double, 9> K{};
    std::array<double, 9> K_inv{};
    std::array<double, 16> pose{};
    std::array<double, 16> pose_inv{};
    Vec3d origin{};  ///< pose translation: the camera centre in the world
    uint32_t width = 0;
    uint32_t height = 0;
};

/// Validates `camera` (finite, invertible K, rigid pose, non-zero size) and completes the
/// inverses it does not provide. Throws std::invalid_argument.
CameraGeometry make_camera_geometry(const CameraModel& camera);

/// Unit world direction of the ray through pixel (x, y), as `DepthMap.populate` computes it:
/// K⁻¹·[x, y, 1], then pose·[·, 1], minus the camera origin, normalized.
Vec3d pixel_ray(const CameraGeometry& camera, uint32_t x, uint32_t y) noexcept;

/// Flat pixel index (y·W + x) of a world point, as `DepthMap.query` finds it: pose⁻¹, K, the
/// perspective divide and half-to-even rounding. Empty behind the camera or out of frame.
std::optional<size_t> pixel_index(const CameraGeometry& camera, const Vec3d& world) noexcept;

}  // namespace oc::detail
