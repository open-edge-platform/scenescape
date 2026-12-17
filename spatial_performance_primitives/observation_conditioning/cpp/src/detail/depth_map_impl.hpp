// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include <memory>
#include <vector>

#include "detail/camera.hpp"
#include "detail/map_lookup.hpp"
#include "observation_conditioning/depth_map.hpp"

namespace oc {

struct DepthMap::Impl {
    std::shared_ptr<const SceneGeometry> geometry;
    CameraModel camera;              // as given
    detail::CameraGeometry geometry_camera;  // validated, with inverses
    uint32_t layers = 0;
    std::vector<float> t_hit;    // H·W·L
    std::vector<float> normals;  // H·W·L·3

    detail::MapLookup lookup() const noexcept {
        return {geometry_camera, t_hit.data(), normals.data(), layers};
    }
};

}  // namespace oc
