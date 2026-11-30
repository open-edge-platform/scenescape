// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include "observation_conditioning/depth_map.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <stdexcept>
#include <utility>

#include <tbb/blocked_range2d.h>
#include <tbb/parallel_for.h>

#include "detail/depth_map_impl.hpp"
#include "detail/embree.hpp"
#include "detail/executor.hpp"
#include "observation_conditioning/constants.hpp"

namespace oc {
namespace {

using detail::Vec3f;

constexpr uint32_t kTilePixels = 16;  // bake tile edge (design §5.7)
constexpr size_t kBytesPerSlot = 4 * sizeof(float);  // t_hit + normal

/// Casts one pixel ray and peels up to `layers` successive surfaces, as `DepthMap._peel_rays`:
/// float32 arithmetic, the next origin nudged PEEL_EPS past each hit, and a miss ending the ray
/// (the remaining slots keep their inf / NaN fill).
void peel(RTCScene scene, const Vec3f& origin, const Vec3f& dir, uint32_t layers, float* t_hit,
          float* normals) noexcept {
    const auto eps = static_cast<float>(constants::PEEL_EPS);
    float cumulative = 0.f;  // distance along dir from origin to the current origin
    Vec3f current = origin;
    for (uint32_t layer = 0; layer < layers; ++layer) {
        const detail::RayHit hit = detail::intersect(scene, current, dir);
        if (!std::isfinite(hit.t)) {
            return;
        }
        const float t_total = cumulative + hit.t;
        t_hit[layer] = t_total;
        std::copy(hit.normal.begin(), hit.normal.end(), normals + 3 * layer);
        cumulative = t_total + eps;
        for (int k = 0; k < 3; ++k) {
            current[k] = origin[k] + cumulative * dir[k];
        }
    }
}

size_t map_slots(uint32_t width, uint32_t height, uint32_t layers, size_t max_map_bytes) {
    const size_t pixels = static_cast<size_t>(width) * height;
    if (pixels > std::numeric_limits<size_t>::max() / kBytesPerSlot / layers) {
        throw std::invalid_argument("oc::DepthMap: map size overflows");
    }
    const size_t slots = pixels * layers;
    if (max_map_bytes != 0 && slots * kBytesPerSlot > max_map_bytes) {
        throw std::invalid_argument("oc::DepthMap: map exceeds max_map_bytes");
    }
    return slots;
}

}  // namespace

DepthMap::DepthMap(std::shared_ptr<const SceneGeometry> geometry, const CameraModel& camera,
                   const DepthMapOptions& options, const ExecutionOptions& execution)
    : impl_(std::make_unique<Impl>()) {
    if (!geometry) {
        throw std::invalid_argument("oc::DepthMap: null geometry");
    }
    if (options.num_layers == 0) {
        throw std::invalid_argument("oc::DepthMap: num_layers must be >= 1");
    }
    Impl& m = *impl_;
    m.geometry = std::move(geometry);
    m.camera = camera;
    m.geometry_camera = detail::make_camera_geometry(camera);
    m.layers = options.num_layers;
    const uint32_t width = m.geometry_camera.width;
    const uint32_t height = m.geometry_camera.height;
    const size_t slots = map_slots(width, height, m.layers, options.max_map_bytes);
    m.t_hit.assign(slots, std::numeric_limits<float>::infinity());
    m.normals.assign(3 * slots, std::numeric_limits<float>::quiet_NaN());

    // Tiles write disjoint pixels: no locks, one implicit join (design §5.8).
    const RTCScene scene = m.geometry->impl().scene;
    const Vec3f origin = detail::cast<float>(m.geometry_camera.origin);
    detail::Executor(execution).run([&] {
        tbb::parallel_for(tbb::blocked_range2d<uint32_t>(0, height, kTilePixels, 0, width, kTilePixels),
                          [&](const tbb::blocked_range2d<uint32_t>& tile) {
            for (uint32_t y = tile.rows().begin(); y < tile.rows().end(); ++y) {
                for (uint32_t x = tile.cols().begin(); x < tile.cols().end(); ++x) {
                    const size_t slot = (static_cast<size_t>(y) * width + x) * m.layers;
                    const Vec3f dir = detail::cast<float>(detail::pixel_ray(m.geometry_camera, x, y));
                    peel(scene, origin, dir, m.layers, &m.t_hit[slot], &m.normals[3 * slot]);
                }
            }
        });
    });
}

DepthMap::~DepthMap() = default;
DepthMap::DepthMap(DepthMap&&) noexcept = default;
DepthMap& DepthMap::operator=(DepthMap&&) noexcept = default;

void DepthMap::query(const double* world_xyz, size_t n, double* t_hit, double* normals) const noexcept {
    const Impl& m = *impl_;
    const size_t layers = m.layers;
    for (size_t i = 0; i < n; ++i) {
        const detail::Vec3d point = {world_xyz[3 * i], world_xyz[3 * i + 1], world_xyz[3 * i + 2]};
        const auto pixel = detail::pixel_index(m.geometry_camera, point);
        for (size_t layer = 0; layer < layers; ++layer) {
            const size_t out = i * layers + layer;
            if (pixel) {
                const size_t slot = *pixel * layers + layer;
                t_hit[out] = m.t_hit[slot];
                for (int k = 0; k < 3; ++k) {
                    normals[3 * out + k] = m.normals[3 * slot + k];
                }
            } else {
                t_hit[out] = detail::kInf;
                for (int k = 0; k < 3; ++k) {
                    normals[3 * out + k] = detail::kNaN;
                }
            }
        }
    }
}

void DepthMap::cast(const float* origins, bool broadcast_origin, const float* dirs, size_t n,
                    float* t_hit, float* normals) const noexcept {
    const RTCScene scene = impl_->geometry->impl().scene;
    for (size_t i = 0; i < n; ++i) {
        const float* o = broadcast_origin ? origins : origins + 3 * i;
        const detail::RayHit hit = detail::intersect(scene, {o[0], o[1], o[2]},
                                                     {dirs[3 * i], dirs[3 * i + 1], dirs[3 * i + 2]});
        t_hit[i] = hit.t;
        std::copy(hit.normal.begin(), hit.normal.end(), normals + 3 * i);
    }
}

std::span<const float> DepthMap::t_hit_map() const noexcept { return impl_->t_hit; }
std::span<const float> DepthMap::normal_map() const noexcept { return impl_->normals; }
uint32_t DepthMap::width() const noexcept { return impl_->geometry_camera.width; }
uint32_t DepthMap::height() const noexcept { return impl_->geometry_camera.height; }
uint32_t DepthMap::layers() const noexcept { return impl_->layers; }
const CameraModel& DepthMap::camera() const noexcept { return impl_->camera; }
const SceneGeometry& DepthMap::geometry() const noexcept { return *impl_->geometry; }

}  // namespace oc
