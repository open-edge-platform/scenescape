// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include "support/fixtures.hpp"

#include <algorithm>
#include <bit>
#include <cmath>
#include <limits>
#include <set>

#include "detail/vec3.hpp"

namespace oc::test {

using namespace detail::vector_ops;
using detail::Vec3d;

std::filesystem::path data_dir() { return OC_TEST_DATA_DIR; }
std::filesystem::path python_dir() { return OC_PYTHON_PACKAGE_DIR; }

Mesh plane_z(float z, float half) {
    return {{-half, -half, z, half, -half, z, half, half, z, -half, half, z}, {0, 1, 2, 0, 2, 3}};
}

void append(Mesh& mesh, const Mesh& other) {
    const auto base = static_cast<uint32_t>(mesh.vertices.size() / 3);
    mesh.vertices.insert(mesh.vertices.end(), other.vertices.begin(), other.vertices.end());
    for (const uint32_t index : other.indices) {
        mesh.indices.push_back(base + index);
    }
}

std::shared_ptr<const SceneGeometry> geometry(const Mesh& mesh) { return SceneGeometry::create(mesh.view()); }

CameraModel tiny_camera() {
    CameraModel camera;
    camera.K = {1, 0, 1, 0, 1, 1, 0, 0, 1};
    camera.pose = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1};
    camera.width = 3;
    camera.height = 3;
    return camera;
}

CameraModel look_at(const std::array<double, 3>& eye, const std::array<double, 3>& target, uint32_t width,
                    uint32_t height, double focal) {
    const Vec3d forward = detail::normalized(Vec3d(target) - Vec3d(eye));
    const Vec3d right = detail::normalized(detail::cross(forward, Vec3d(kUp)));
    const Vec3d down = detail::cross(forward, right);
    CameraModel camera;
    camera.K = {focal, 0, width / 2.0, 0, focal, height / 2.0, 0, 0, 1};
    camera.pose = {right[0], down[0], forward[0], eye[0], right[1], down[1], forward[1], eye[1],
                   right[2], down[2], forward[2], eye[2], 0, 0, 0, 1};
    camera.width = width;
    camera.height = height;
    return camera;
}

fg::FrustumObservation observation(const std::array<double, 3>& origin, const std::array<double, 3>& centroid,
                                   double sigma_d, double sigma_h, double sigma_v, double band) {
    const Vec3d ray = Vec3d(centroid) - Vec3d(origin);
    const double depth = detail::norm(ray);
    const Vec3d r = ray / depth;
    Vec3d e_h = detail::cross(r, Vec3d(kUp));
    e_h = e_h / std::max(detail::norm(e_h), 1e-12);
    const Vec3d e_v = detail::cross(r, e_h);
    fg::FrustumObservation o{};
    for (int i = 0; i < 3; ++i) {
        o.ray[i] = static_cast<float>(r[i]);
        for (int j = 0; j < 3; ++j) {
            o.Sigma[3 * i + j] = static_cast<float>(sigma_d * sigma_d * r[i] * r[j] + sigma_h * sigma_h * e_h[i] * e_h[j] +
                                                    sigma_v * sigma_v * e_v[i] * e_v[j]);
        }
    }
    o.depth_est = static_cast<float>(depth);
    o.depth_sigma = static_cast<float>(sigma_d);
    o.depth_lo = static_cast<float>(std::max(depth - band, 0.0));
    o.depth_hi = static_cast<float>(depth + band);
    return o;
}

const OcbFile& baseline() {
    static const OcbFile file(data_dir() / "mvp-original.ocb");
    return file;
}

std::vector<std::string> scenario_names(const OcbFile& file) {
    std::set<std::string> names;
    for (const auto& [key, array] : file.arrays()) {
        if (key.rfind("s/", 0) == 0) {
            names.insert(key.substr(2, key.find('/', 2) - 2));
        }
    }
    return {names.begin(), names.end()};
}

Scenario load_scenario(const OcbFile& file, const std::string& name) {
    const std::string prefix = "s/" + name + "/";
    const auto get = [&](const std::string& key) -> const Array& { return file.at(prefix + key); };
    Scenario s;
    s.name = name;
    const auto mesh_id = get("info/mesh").as<uint8_t>();
    const std::string mesh(mesh_id.begin(), mesh_id.end());
    s.mesh = {file.at("mesh/" + mesh + "/vertices").as<float>(), file.at("mesh/" + mesh + "/indices").as<uint32_t>()};
    s.layers = get("info/num_layers").as<uint32_t>()[0];
    s.map_stride = get("info/map_stride").as<uint32_t>()[0];

    // K is 3×3, or 3×4 with a trailing zero column (the binding trims it the same way).
    const Array& k = get("cam/K");
    const size_t columns = k.shape.at(1);
    for (size_t row = 0; row < 3; ++row) {
        for (size_t col = 0; col < 3; ++col) {
            s.camera.K[3 * row + col] = k.as<double>()[row * columns + col];
        }
    }
    const auto pose = get("cam/pose").as<double>();
    std::copy(pose.begin(), pose.end(), s.camera.pose.begin());
    const auto size = get("cam/size").as<uint32_t>();
    s.camera.width = size[0];
    s.camera.height = size[1];

    const auto mu = get("obs/mu").as<double>();
    const auto sigma = get("obs/Sigma").as<float>();
    const auto ray = get("obs/ray").as<float>();
    const auto depth_est = get("obs/depth_est").as<float>();
    const auto depth_hi = get("obs/depth_hi").as<float>();
    const auto depth_lo = get("obs/depth_lo").as<float>();
    const auto depth_sigma = get("obs/depth_sigma").as<float>();
    s.origins.assign(mu.begin(), mu.end());
    s.observations.resize(depth_est.size());
    for (size_t i = 0; i < depth_est.size(); ++i) {
        fg::FrustumObservation& o = s.observations[i];
        std::copy_n(&ray[3 * i], 3, o.ray);
        std::copy_n(&sigma[9 * i], 9, o.Sigma);
        o.depth_est = depth_est[i];
        o.depth_hi = depth_hi[i];
        o.depth_lo = depth_lo[i];
        o.depth_sigma = depth_sigma[i];
    }
    return s;
}

namespace {
bool same_bits(double a, double b) noexcept { return std::bit_cast<uint64_t>(a) == std::bit_cast<uint64_t>(b); }
}  // namespace

bool identical(const DecisionTrace& a, const DecisionTrace& b) noexcept {
    return a.flags == b.flags && same_bits(a.signed_angle, b.signed_angle) &&
           same_bits(a.total_occ_fraction, b.total_occ_fraction) && same_bits(a.occlusion_pre, b.occlusion_pre) &&
           same_bits(a.wall_pre, b.wall_pre) && same_bits(a.occlusion_post, b.occlusion_post) &&
           same_bits(a.wall_post, b.wall_post) && same_bits(a.beta, b.beta);
}

bool identical(const ConditionedDepth& a, const ConditionedDepth& b) noexcept {
    return same_bits(a.depth, b.depth) && same_bits(a.variance, b.variance);
}

uint32_t ulp_distance(float a, float b) noexcept {
    if ((std::isnan(a) && std::isnan(b)) || a == b) {
        return 0;
    }
    if (std::isnan(a) || std::isnan(b)) {
        return std::numeric_limits<uint32_t>::max();
    }
    // Map the float order onto unsigned integers.
    const auto ordered = [](float v) {
        const auto bits = std::bit_cast<uint32_t>(v);
        return (bits & 0x80000000u) != 0 ? ~bits : bits | 0x80000000u;
    };
    const uint32_t x = ordered(a);
    const uint32_t y = ordered(b);
    return x > y ? x - y : y - x;
}

}  // namespace oc::test
