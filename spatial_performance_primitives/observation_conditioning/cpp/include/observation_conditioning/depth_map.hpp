// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include <cstddef>
#include <cstdint>
#include <memory>
#include <span>

#include "observation_conditioning/scene_geometry.hpp"
#include "observation_conditioning/types.hpp"

namespace oc {

/// Per-pixel camera-range (`t_hit`) and normal maps of one camera, baked at construction with
/// `num_layers` depth-peeled layers (the C++ form of the MVP's `DepthMap`). Immutable and
/// thread-safe after construction.
///
/// Conventions (as the MVP): ranges are distances along the unit pixel ray; a miss, a pixel out
/// of frame or a point behind the camera reads `inf` with NaN normals, except in cast(), which
/// returns 0 normals on a miss (Open3D's convention).
class OC_API DepthMap {
public:
    /// Bakes the maps. Throws std::invalid_argument for an invalid camera (zero size, singular K,
    /// non-rigid pose, non-finite values), zero layers or a map over `max_map_bytes`.
    DepthMap(std::shared_ptr<const SceneGeometry> geometry, const CameraModel& camera,
             const DepthMapOptions& options = {}, const ExecutionOptions& execution = {});
    ~DepthMap();
    DepthMap(DepthMap&&) noexcept;
    DepthMap& operator=(DepthMap&&) noexcept;
    DepthMap(const DepthMap&) = delete;
    DepthMap& operator=(const DepthMap&) = delete;

    /// Looks world points (n·3) up in the maps by nearest pixel (half-to-even rounding).
    /// Writes t_hit (n·L) and normals (n·L·3).
    void query(const double* world_xyz, size_t n, double* t_hit, double* normals) const noexcept;

    /// Casts n rays from `origins` (n·3, or one origin when `broadcast_origin`) along unit `dirs`
    /// (n·3). Writes t_hit (n; inf on a miss) and normals (n·3; 0 on a miss).
    void cast(const float* origins, bool broadcast_origin, const float* dirs, size_t n,
              float* t_hit, float* normals) const noexcept;

    std::span<const float> t_hit_map() const noexcept;   ///< H·W·L, C order (y, x, layer)
    std::span<const float> normal_map() const noexcept;  ///< H·W·L·3
    uint32_t width() const noexcept;
    uint32_t height() const noexcept;
    uint32_t layers() const noexcept;
    const CameraModel& camera() const noexcept;
    const SceneGeometry& geometry() const noexcept;

    struct Impl;  ///< defined in the library sources
    const Impl& impl() const noexcept { return *impl_; }

private:
    std::unique_ptr<Impl> impl_;
};

}  // namespace oc
