// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include "detail/camera.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <stdexcept>
#include <string>

namespace oc {
namespace {

constexpr double kRigidTolerance = 1e-5;  // |R·Rᵀ - I| for poses that come from float32 pose_mat

template <size_t N>
bool all_finite_values(const std::array<double, N>& values) {
    return std::all_of(values.begin(), values.end(), [](double v) { return std::isfinite(v); });
}

uint32_t image_extent(float value, const char* name) {
    if (!(value >= 1.f) || value != std::floor(value) ||
        value > static_cast<float>(std::numeric_limits<uint32_t>::max())) {
        throw std::invalid_argument(std::string("oc::CameraModel: invalid image ") + name);
    }
    return static_cast<uint32_t>(value);
}

std::array<double, 9> invert3x3(const std::array<double, 9>& m) {
    const double c00 = m[4] * m[8] - m[5] * m[7];
    const double c01 = m[5] * m[6] - m[3] * m[8];
    const double c02 = m[3] * m[7] - m[4] * m[6];
    const double det = m[0] * c00 + m[1] * c01 + m[2] * c02;
    if (!std::isfinite(det) || det == 0.0) {
        throw std::invalid_argument("oc::CameraModel: K is singular");
    }
    return {c00 / det, (m[2] * m[7] - m[1] * m[8]) / det, (m[1] * m[5] - m[2] * m[4]) / det,
            c01 / det, (m[0] * m[8] - m[2] * m[6]) / det, (m[2] * m[3] - m[0] * m[5]) / det,
            c02 / det, (m[1] * m[6] - m[0] * m[7]) / det, (m[0] * m[4] - m[1] * m[3]) / det};
}

void require_rigid(const std::array<double, 16>& p) {
    if (p[12] != 0.0 || p[13] != 0.0 || p[14] != 0.0 || p[15] != 1.0) {
        throw std::invalid_argument("oc::CameraModel: pose bottom row must be [0, 0, 0, 1]");
    }
    for (int i = 0; i < 3; ++i) {
        for (int j = 0; j < 3; ++j) {
            const double rrt = (p[4 * i] * p[4 * j] + p[4 * i + 1] * p[4 * j + 1]) + p[4 * i + 2] * p[4 * j + 2];
            if (std::abs(rrt - (i == j ? 1.0 : 0.0)) > kRigidTolerance) {
                throw std::invalid_argument("oc::CameraModel: pose rotation is not orthonormal");
            }
        }
    }
}

/// [R | t]⁻¹ = [Rᵀ | -Rᵀ·t].
std::array<double, 16> invert_rigid(const std::array<double, 16>& p) {
    std::array<double, 16> inv{};
    for (int i = 0; i < 3; ++i) {
        for (int j = 0; j < 3; ++j) {
            inv[4 * i + j] = p[4 * j + i];
        }
        inv[4 * i + 3] = -((inv[4 * i] * p[3] + inv[4 * i + 1] * p[7]) + inv[4 * i + 2] * p[11]);
    }
    inv[15] = 1.0;
    return inv;
}

}  // namespace

CameraModel CameraModel::from_fg(const fg::Intrinsics& intrinsics, const float pose_mat[16]) {
    CameraModel camera;
    camera.K = {intrinsics.fx, 0.0, intrinsics.cx, 0.0, intrinsics.fy, intrinsics.cy, 0.0, 0.0, 1.0};
    std::copy(pose_mat, pose_mat + 16, camera.pose.begin());
    camera.width = image_extent(intrinsics.width, "width");
    camera.height = image_extent(intrinsics.height, "height");
    return camera;
}

namespace detail {

CameraGeometry make_camera_geometry(const CameraModel& camera) {
    if (camera.width == 0 || camera.height == 0) {
        throw std::invalid_argument("oc::CameraModel: zero image size");
    }
    if (!all_finite_values(camera.K) || !all_finite_values(camera.pose)) {
        throw std::invalid_argument("oc::CameraModel: non-finite K or pose");
    }
    require_rigid(camera.pose);
    CameraGeometry geometry;
    geometry.K = camera.K;
    geometry.pose = camera.pose;
    geometry.K_inv = camera.K_inv ? *camera.K_inv : invert3x3(camera.K);
    geometry.pose_inv = camera.pose_inv ? *camera.pose_inv : invert_rigid(camera.pose);
    if (!all_finite_values(geometry.K_inv) || !all_finite_values(geometry.pose_inv)) {
        throw std::invalid_argument("oc::CameraModel: non-finite K_inv or pose_inv");
    }
    geometry.origin = {camera.pose[3], camera.pose[7], camera.pose[11]};
    geometry.width = camera.width;
    geometry.height = camera.height;
    return geometry;
}

Vec3d pixel_ray(const CameraGeometry& camera, uint32_t x, uint32_t y) noexcept {
    const auto& ki = camera.K_inv;
    const auto& e = camera.pose;
    const double px = x;
    const double py = y;
    // dummy_pixel_map @ inv(K).T, with the homogeneous pixel [x, y, 1]
    const Vec3d cam = {(px * ki[0] + py * ki[1]) + ki[2], (px * ki[3] + py * ki[4]) + ki[5],
                       (px * ki[6] + py * ki[7]) + ki[8]};
    // [cam, 1] @ extrinsics.T
    Vec3d world{};
    for (int j = 0; j < 3; ++j) {
        world[j] = ((cam[0] * e[4 * j] + cam[1] * e[4 * j + 1]) + cam[2] * e[4 * j + 2]) + e[4 * j + 3];
    }
    return normalized(world - camera.origin);
}

std::optional<size_t> pixel_index(const CameraGeometry& camera, const Vec3d& world) noexcept {
    const auto& pi = camera.pose_inv;
    const auto& k = camera.K;
    // [p, 1] @ inv(extrinsics).T, then @ K.T (the 3×4 [K | 0] adds an exact 0)
    Vec3d cam{};
    for (int j = 0; j < 3; ++j) {
        cam[j] = ((pi[4 * j] * world[0] + pi[4 * j + 1] * world[1]) + pi[4 * j + 2] * world[2]) + pi[4 * j + 3];
    }
    const double u = (k[0] * cam[0] + k[1] * cam[1]) + k[2] * cam[2];
    const double v = (k[3] * cam[0] + k[4] * cam[1]) + k[5] * cam[2];
    const double w = (k[6] * cam[0] + k[7] * cam[1]) + k[8] * cam[2];
    // np.round is half-to-even, as nearbyint in the default rounding mode. The bounds are tested
    // on the doubles, so NaN and ±inf fail them (NumPy's astype(int) maps them to INT64_MIN).
    const double x = std::nearbyint(u / w);
    const double y = std::nearbyint(v / w);
    if (!(w > 0.0 && x >= 0.0 && x < camera.width && y >= 0.0 && y < camera.height)) {
        return std::nullopt;
    }
    return static_cast<size_t>(y) * camera.width + static_cast<size_t>(x);
}

}  // namespace detail
}  // namespace oc
