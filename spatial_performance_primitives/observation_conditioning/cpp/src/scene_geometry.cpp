// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include "observation_conditioning/scene_geometry.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <stdexcept>
#include <utility>

#include "detail/embree.hpp"

namespace oc {
namespace {

void validate(const MeshView& mesh) {
    if (mesh.vertices.empty() || mesh.indices.empty()) {
        throw std::invalid_argument("oc::SceneGeometry: the mesh is empty");
    }
    if (mesh.vertices.size() % 3 != 0 || mesh.indices.size() % 3 != 0) {
        throw std::invalid_argument("oc::SceneGeometry: vertices and indices must be xyz / triangle triples");
    }
    const size_t num_vertices = mesh.vertices.size() / 3;
    if (num_vertices > std::numeric_limits<uint32_t>::max()) {
        throw std::invalid_argument("oc::SceneGeometry: more than 2^32 - 1 vertices");
    }
    if (!std::all_of(mesh.vertices.begin(), mesh.vertices.end(), [](float v) { return std::isfinite(v); })) {
        throw std::invalid_argument("oc::SceneGeometry: non-finite vertex coordinate");
    }
    if (!std::all_of(mesh.indices.begin(), mesh.indices.end(), [&](uint32_t i) { return i < num_vertices; })) {
        throw std::invalid_argument("oc::SceneGeometry: triangle index out of range");
    }
}

}  // namespace

SceneGeometry::Impl::~Impl() {
    if (scene != nullptr) {
        rtcReleaseScene(scene);
    }
}

SceneGeometry::SceneGeometry(std::unique_ptr<Impl> impl) noexcept : impl_(std::move(impl)) {}
SceneGeometry::~SceneGeometry() = default;

std::shared_ptr<const SceneGeometry> SceneGeometry::create(const MeshView& mesh, std::shared_ptr<Device> device) {
    if (!device) {
        throw std::invalid_argument("oc::SceneGeometry: null device");
    }
    validate(mesh);
    auto impl = std::make_unique<Impl>();
    impl->num_vertices = mesh.vertices.size() / 3;
    impl->num_triangles = mesh.indices.size() / 3;
    const RTCDevice rtc_device = device->impl().device;
    impl->device = std::move(device);

    // The scene and geometry setup of Open3D 0.19's RaycastingScene (flags, buffer formats,
    // default build quality); the commit happens here, eagerly, instead of on the first query.
    impl->scene = rtcNewScene(rtc_device);
    detail::throw_on_embree_error(rtc_device, "oc::SceneGeometry: rtcNewScene");
    rtcSetSceneFlags(impl->scene, RTC_SCENE_FLAG_ROBUST | RTC_SCENE_FLAG_FILTER_FUNCTION_IN_ARGUMENTS);

    RTCGeometry geometry = rtcNewGeometry(rtc_device, RTC_GEOMETRY_TYPE_TRIANGLE);
    auto* vertices = static_cast<float*>(rtcSetNewGeometryBuffer(
        geometry, RTC_BUFFER_TYPE_VERTEX, 0, RTC_FORMAT_FLOAT3, 3 * sizeof(float), impl->num_vertices));
    auto* indices = static_cast<uint32_t*>(rtcSetNewGeometryBuffer(
        geometry, RTC_BUFFER_TYPE_INDEX, 0, RTC_FORMAT_UINT3, 3 * sizeof(uint32_t), impl->num_triangles));
    if (vertices == nullptr || indices == nullptr) {
        rtcReleaseGeometry(geometry);
        detail::throw_on_embree_error(rtc_device, "oc::SceneGeometry: rtcSetNewGeometryBuffer");
        throw std::runtime_error("oc::SceneGeometry: rtcSetNewGeometryBuffer failed");
    }
    std::copy(mesh.vertices.begin(), mesh.vertices.end(), vertices);
    std::copy(mesh.indices.begin(), mesh.indices.end(), indices);
    rtcSetGeometryEnableFilterFunctionFromArguments(geometry, true);
    rtcCommitGeometry(geometry);
    rtcAttachGeometry(impl->scene, geometry);
    rtcReleaseGeometry(geometry);
    rtcCommitScene(impl->scene);
    detail::throw_on_embree_error(rtc_device, "oc::SceneGeometry: BVH build");
    return std::shared_ptr<const SceneGeometry>(new SceneGeometry(std::move(impl)));
}

void SceneGeometry::cast(const float* origins, bool broadcast_origin, const float* dirs, size_t n,
                         float* t_hit, float* normals) const noexcept {
    for (size_t i = 0; i < n; ++i) {
        const float* o = broadcast_origin ? origins : origins + 3 * i;
        const detail::RayHit hit = detail::intersect(impl_->scene, {o[0], o[1], o[2]},
                                                     {dirs[3 * i], dirs[3 * i + 1], dirs[3 * i + 2]});
        t_hit[i] = hit.t;
        std::copy(hit.normal.begin(), hit.normal.end(), normals + 3 * i);
    }
}

size_t SceneGeometry::num_vertices() const noexcept { return impl_->num_vertices; }
size_t SceneGeometry::num_triangles() const noexcept { return impl_->num_triangles; }

}  // namespace oc
