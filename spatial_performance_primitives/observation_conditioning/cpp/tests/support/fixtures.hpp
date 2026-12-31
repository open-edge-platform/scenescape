// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include <array>
#include <cstdint>
#include <filesystem>
#include <memory>
#include <string>
#include <vector>

#include <frustum_gaussian/types.hpp>

#include "observation_conditioning/scene_geometry.hpp"
#include "observation_conditioning/types.hpp"
#include "support/ocb.hpp"

// Shared test fixtures: synthetic meshes and cameras, observations, and the frozen corpus.
namespace oc::test {

std::filesystem::path data_dir();     ///< the package's tests/data
std::filesystem::path python_dir();   ///< the package's python/observation_conditioning

struct Mesh {
    std::vector<float> vertices;
    std::vector<uint32_t> indices;
    MeshView view() const { return {vertices, indices}; }
};

/// Square of half-size `half` at height z (axis 2) or at depth z along the camera's +z; its
/// triangles are CCW seen from +z, so Embree's Ng is +z.
Mesh plane_z(float z, float half = 10.f);
/// Appends `other`, offsetting its indices.
void append(Mesh& mesh, const Mesh& other);

std::shared_ptr<const SceneGeometry> geometry(const Mesh& mesh);

/// The Python tests' camera: K = [[1, 0, 1], [0, 1, 1], [0, 0, 1]], identity pose, 3×3 pixels.
CameraModel tiny_camera();
/// Pinhole camera at `eye` looking at `target` (OpenCV axes, world Z up).
CameraModel look_at(const std::array<double, 3>& eye, const std::array<double, 3>& target,
                    uint32_t width, uint32_t height, double focal);

inline constexpr std::array<double, 3> kUp = {0.0, 0.0, 1.0};

/// An observation of `centroid` from `origin`, built as scenarios.observations: Σ diagonal in
/// the ray frame [r, e_h, e_v] with σ_d, σ_h, σ_v; depth_hi = depth + band.
fg::FrustumObservation observation(const std::array<double, 3>& origin, const std::array<double, 3>& centroid,
                                   double sigma_d = 0.3, double sigma_h = 0.15, double sigma_v = 0.45,
                                   double band = 1.0);

/// The frozen baseline tests/data/mvp-original.ocb (loaded once).
const OcbFile& baseline();

/// One corpus scenario rebuilt from the baseline.
struct Scenario {
    std::string name;
    MeshView mesh;
    CameraModel camera;
    uint32_t layers = 1;
    uint32_t map_stride = 1;
    std::vector<fg::FrustumObservation> observations;
    std::vector<double> origins;  ///< the MVP dict's mu (n·3)
};
std::vector<std::string> scenario_names(const OcbFile& file);
Scenario load_scenario(const OcbFile& file, const std::string& name);

/// Bitwise equality of every field (NaNs included; the struct padding is ignored).
bool identical(const DecisionTrace& a, const DecisionTrace& b) noexcept;
bool identical(const ConditionedDepth& a, const ConditionedDepth& b) noexcept;

/// Distance in float32 units in the last place (0 when equal, also for equal infinities or
/// two NaNs; max when only one is NaN).
uint32_t ulp_distance(float a, float b) noexcept;

}  // namespace oc::test
