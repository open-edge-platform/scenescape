// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <span>

#include <frustum_gaussian/types.hpp>

#include "observation_conditioning/export.hpp"

/// Observation conditioning: scene-mesh conditioning of frustum-Gaussian depths (namespace `oc`).
/// All inputs and outputs are in the world frame; matrices are row-major (`fg` conventions).
namespace oc {

/// Static world-frame triangle mesh. The spans only need to outlive the call they are passed to.
struct MeshView {
    std::span<const float> vertices;    ///< 3·V coordinates, xyz per vertex
    std::span<const uint32_t> indices;  ///< 3·T vertex indices, one triangle per triple
};

/// Pinhole camera: intrinsics K and the camera→world pose (the `fg` `pose_mat` layout).
struct OC_API CameraModel {
    std::array<double, 9> K{};      ///< 3×3 row-major [[fx, s, cx], [0, fy, cy], [0, 0, 1]]
    std::array<double, 16> pose{};  ///< 4×4 row-major [R | t; 0 0 0 1], t = camera origin
    uint32_t width = 0;             ///< image width in pixels (= depth-map width)
    uint32_t height = 0;            ///< image height in pixels
    /// Optional exact inverses (row-major). The Python binding passes NumPy's, which keeps ray
    /// directions and pixel lookups closer to the reference; otherwise they are computed here.
    std::optional<std::array<double, 9>> K_inv;
    std::optional<std::array<double, 16>> pose_inv;

    /// Camera from `fg` intrinsics (with their image size) and an `fg` row-major pose.
    static CameraModel from_fg(const fg::Intrinsics& intrinsics, const float pose_mat[16]);
};

/// Depth-map bake settings.
struct DepthMapOptions {
    uint32_t num_layers = 1;   ///< depth-peeling layers per pixel (layer 0 = first hit)
    size_t max_map_bytes = 0;  ///< 0 = unlimited; otherwise W·H·L·16 bytes must fit
};

/// Threading of the bake and of AmodalReasoner::condition (design §5.8).
struct ExecutionOptions {
    int max_threads = 0;            ///< 0 = TBB default; > 0 runs in an own tbb::task_arena
    size_t parallel_threshold = 64; ///< condition() runs in parallel only for N ≥ threshold
};

/// Conditioned depth Gaussian along the observation ray (float64, as the MVP returns).
struct ConditionedDepth {
    double depth;
    double variance;
};

/// Per-object decision bits; identical to the Python `DECISION_FLAGS` and the baseline.
enum DecisionFlags : uint16_t {
    FREE_3D = 1u << 0,          ///< no scene support below the object: passthrough
    OCCLUDED = 1u << 1,         ///< an occluder bounds the depth from below
    WALL_VERTICAL = 1u << 2,    ///< the centroid hit passes the signed vertical test
    WALL_SPECTRUM = 1u << 3,    ///< only the centroid→top spectrum found a wall
    TOTAL_OCCLUSION = 1u << 4,  ///< ≥ 90% of the object's column is hidden
    WALL_DROPPED = 1u << 5,     ///< the wall was the occluder's own face and is ignored
    EMPTY_INTERVAL = 1u << 6,   ///< crossed bounds: midpoint fallback
    UPDATED = 1u << 7,          ///< the depth Gaussian was re-bounded
};

/// Optional per-object trace of condition(); the same fields as the reference's
/// `trace["decisions"]` (and the baseline's `dec/*` arrays), plus `beta`.
struct DecisionTrace {
    uint16_t flags;             ///< DecisionFlags
    double signed_angle;        ///< signed wall angle of the centroid hit (deg; NaN on a miss)
    double total_occ_fraction;  ///< blocked fraction of the 9-target column
    double occlusion_pre;       ///< occlusion stage output (NaN or inf when absent)
    double wall_pre;            ///< wall stage output (NaN when absent)
    double occlusion_post;      ///< lower bound after the total-occlusion override
    double wall_post;           ///< upper bound after the total-occlusion override
    double beta;                ///< standardized upper truncation bound (inf without a wall)
};

/// Result of the noexcept hot path.
enum class Status : uint8_t {
    Ok,
    InvalidArgument,  ///< null pointer with n > 0
    NonFiniteInput,   ///< non-finite or zero ray, non-finite depth_est / Sigma / origin, NaN depth_hi
};

}  // namespace oc
