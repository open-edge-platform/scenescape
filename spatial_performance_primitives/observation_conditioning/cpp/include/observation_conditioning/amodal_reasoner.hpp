// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include <array>
#include <cstddef>
#include <memory>

#include <frustum_gaussian/types.hpp>

#include "observation_conditioning/depth_map.hpp"
#include "observation_conditioning/types.hpp"

namespace oc {

/// Conditions each observation's depth along its ray on floor contact, occlusion and walls of the
/// static scene (the C++ form of the MVP's `AmodalReasoner.generate`). One instance per camera;
/// immutable, so condition() may run concurrently from any number of threads.
class OC_API AmodalReasoner {
public:
    /// Bakes the camera's depth map. Throws std::invalid_argument for a zero or non-finite
    /// `world_up`, and as DepthMap does.
    AmodalReasoner(std::shared_ptr<const SceneGeometry> geometry, const CameraModel& camera,
                   const std::array<double, 3>& world_up, const DepthMapOptions& options = {},
                   const ExecutionOptions& execution = {});
    ~AmodalReasoner();
    AmodalReasoner(AmodalReasoner&&) noexcept;
    AmodalReasoner& operator=(AmodalReasoner&&) noexcept;
    AmodalReasoner(const AmodalReasoner&) = delete;
    AmodalReasoner& operator=(const AmodalReasoner&) = delete;

    /// Conditions n world-frame observations (after fg::transform_to_world). Reads `ray`,
    /// `Sigma`, `depth_est` and `depth_hi`; fg's `mu` (the centroid) is NOT the ray origin.
    /// `origins` (n·3, optional) are per-row ray origins, default the camera origin; the Python
    /// binding passes the MVP dict's `mu`. Writes out[i] and, if given, trace[i].
    /// Returns InvalidArgument / NonFiniteInput without writing any output.
    Status condition(const fg::FrustumObservation* obs, size_t n, ConditionedDepth* out,
                     DecisionTrace* trace = nullptr, const double* origins = nullptr) const noexcept;

    const DepthMap& depth_map() const noexcept;
    const std::array<double, 3>& world_up() const noexcept;

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

}  // namespace oc
