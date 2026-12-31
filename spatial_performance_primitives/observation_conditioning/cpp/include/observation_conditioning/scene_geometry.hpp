// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include <cstddef>
#include <memory>

#include "observation_conditioning/device.hpp"
#include "observation_conditioning/types.hpp"

namespace oc {

/// Immutable ray-casting scene of one static mesh (an Embree BVH). Built once, then shared by all
/// depth maps of the scene and safe for concurrent queries.
class OC_API SceneGeometry {
public:
    /// Copies and validates the mesh and builds the BVH (committed before returning).
    /// Throws std::invalid_argument for an empty, ragged, non-finite or out-of-range mesh and
    /// std::runtime_error for Embree errors.
    static std::shared_ptr<const SceneGeometry> create(
        const MeshView& mesh, std::shared_ptr<Device> device = Device::default_instance());

    ~SceneGeometry();
    SceneGeometry(const SceneGeometry&) = delete;
    SceneGeometry& operator=(const SceneGeometry&) = delete;

    /// Casts n rays from `origins` (n·3, or one origin when `broadcast_origin`) along unit `dirs`
    /// (n·3), as Open3D's `RaycastingScene.cast_rays`. Writes t_hit (n; inf on a miss) and
    /// normals (n·3; 0 on a miss).
    void cast(const float* origins, bool broadcast_origin, const float* dirs, size_t n, float* t_hit,
              float* normals) const noexcept;

    size_t num_vertices() const noexcept;
    size_t num_triangles() const noexcept;

    struct Impl;  ///< defined in the library sources
    const Impl& impl() const noexcept { return *impl_; }

private:
    explicit SceneGeometry(std::unique_ptr<Impl> impl) noexcept;
    std::unique_ptr<Impl> impl_;
};

}  // namespace oc
