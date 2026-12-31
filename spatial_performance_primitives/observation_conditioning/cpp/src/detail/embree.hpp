// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include <cmath>
#include <cstddef>
#include <limits>
#include <memory>
#include <string>

#include <embree4/rtcore.h>

#include "detail/vec3.hpp"
#include "observation_conditioning/device.hpp"
#include "observation_conditioning/scene_geometry.hpp"

// Internal Embree glue; the public headers never include Embree (pimpl, design §5.2).
namespace oc {

struct Device::Impl {
    DeviceOptions options;
    RTCDevice device = nullptr;
    ~Impl();
};

struct SceneGeometry::Impl {
    std::shared_ptr<Device> device;  // keeps the RTCDevice alive as long as the scene
    RTCScene scene = nullptr;
    size_t num_vertices = 0;
    size_t num_triangles = 0;
    ~Impl();
};

namespace detail {

/// Throws std::runtime_error when Embree reported an error on this thread.
void throw_on_embree_error(RTCDevice device, const char* what);

struct RayHit {
    float t;       ///< hit distance; inf on a miss
    Vec3f normal;  ///< unit geometric normal; 0 on a miss
};

/// One ray, set up exactly as Open3D 0.19's RaycastingScene::CastRays: tnear = 0, tfar = inf,
/// rtcIntersect1, and the normal Ng·(1/√(Ng·Ng)) in float.
inline RayHit intersect(RTCScene scene, const Vec3f& origin, const Vec3f& dir) noexcept {
    RTCRayHit rh{};
    rh.ray.org_x = origin[0];
    rh.ray.org_y = origin[1];
    rh.ray.org_z = origin[2];
    rh.ray.dir_x = dir[0];
    rh.ray.dir_y = dir[1];
    rh.ray.dir_z = dir[2];
    rh.ray.tnear = 0.f;
    rh.ray.tfar = std::numeric_limits<float>::infinity();
    rh.ray.mask = ~0u;
    rh.ray.flags = 0;
    rh.hit.geomID = RTC_INVALID_GEOMETRY_ID;
    rh.hit.instID[0] = RTC_INVALID_GEOMETRY_ID;
    rtcIntersect1(scene, &rh);
    if (rh.hit.geomID == RTC_INVALID_GEOMETRY_ID) {
        return {rh.ray.tfar, {0.f, 0.f, 0.f}};
    }
    const float inv_norm =
        1.f / std::sqrt(rh.hit.Ng_x * rh.hit.Ng_x + rh.hit.Ng_y * rh.hit.Ng_y + rh.hit.Ng_z * rh.hit.Ng_z);
    return {rh.ray.tfar, {rh.hit.Ng_x * inv_norm, rh.hit.Ng_y * inv_norm, rh.hit.Ng_z * inv_norm}};
}

}  // namespace detail
}  // namespace oc
