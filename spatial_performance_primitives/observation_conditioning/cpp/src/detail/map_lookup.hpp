// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include <cstddef>
#include <cstdint>

#include "detail/camera.hpp"
#include "detail/vec3.hpp"

namespace oc::detail {

/// Layer-0 value of the depth map at a world point (the reasoner reads only the front hit).
struct MapSample {
    double t;      ///< camera range; inf for a miss, out of frame or behind the camera
    Vec3d normal;  ///< NaN where t is inf
};

/// Non-owning view of a baked map for single-point lookups, as `DepthMap.query(...)[..., 0]`.
class MapLookup {
public:
    MapLookup(const CameraGeometry& camera, const float* t_hit, const float* normals,
              uint32_t layers) noexcept
        : camera_(&camera), t_hit_(t_hit), normals_(normals), layers_(layers) {}

    MapSample operator()(const Vec3d& world) const noexcept {
        const auto pixel = pixel_index(*camera_, world);
        if (!pixel) {
            return {kInf, {kNaN, kNaN, kNaN}};
        }
        const size_t slot = *pixel * layers_;
        const float* n = normals_ + 3 * slot;
        return {t_hit_[slot], {n[0], n[1], n[2]}};
    }

    const CameraGeometry& camera() const noexcept { return *camera_; }

private:
    const CameraGeometry* camera_;
    const float* t_hit_;
    const float* normals_;
    uint32_t layers_;
};

}  // namespace oc::detail
