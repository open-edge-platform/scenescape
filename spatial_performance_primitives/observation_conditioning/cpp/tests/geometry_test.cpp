// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include <gtest/gtest.h>

#include <limits>
#include <stdexcept>

#include "observation_conditioning/depth_map.hpp"
#include "observation_conditioning/device.hpp"
#include "observation_conditioning/scene_geometry.hpp"
#include "support/fixtures.hpp"

namespace oc {
namespace {

TEST(Device, DefaultInstanceIsOneSharedDevice) {
    EXPECT_EQ(Device::default_instance(), Device::default_instance());
    EXPECT_TRUE(Device::default_instance()->options().max_isa.empty());
}

TEST(Device, AcceptsTheParityIsaAndAThreadCap) {
    const Device device({"avx2", 2});
    EXPECT_EQ(device.options().max_isa, "avx2");
    EXPECT_EQ(device.options().build_threads, 2);
}

TEST(Device, RejectsUnknownOptions) {
    EXPECT_THROW(Device({"avx9000"}), std::invalid_argument);
    EXPECT_THROW(Device({"", -1}), std::invalid_argument);
}

TEST(SceneGeometry, BuildsAndReportsItsSize) {
    test::Mesh mesh = test::plane_z(1.f);
    test::append(mesh, test::plane_z(2.f));
    const auto geometry = test::geometry(mesh);
    EXPECT_EQ(geometry->num_vertices(), 8u);
    EXPECT_EQ(geometry->num_triangles(), 4u);
}

TEST(SceneGeometry, CopiesTheMesh) {
    test::Mesh mesh = test::plane_z(2.f);
    const auto geometry = test::geometry(mesh);
    std::fill(mesh.vertices.begin(), mesh.vertices.end(), 0.f);  // the caller's buffer is not used
    const DepthMap map(geometry, test::tiny_camera());
    EXPECT_NEAR(map.t_hit_map()[4], 2.f, 1e-5f);  // centre pixel
}

TEST(SceneGeometry, RejectsInvalidMeshes) {
    const auto rejects = [](std::vector<float> vertices, std::vector<uint32_t> indices) {
        EXPECT_THROW(SceneGeometry::create({vertices, indices}), std::invalid_argument);
    };
    rejects({}, {});
    rejects({0, 0, 0, 1, 0, 0, 0, 1, 0}, {});
    rejects({0, 0, 0, 1}, {0, 0, 0});                                           // ragged
    rejects({0, 0, 0, 1, 0, 0, 0, 1, 0}, {0, 1});                               // ragged
    rejects({0, 0, 0, 1, 0, 0, 0, 1, std::numeric_limits<float>::quiet_NaN()}, {0, 1, 2});
    rejects({0, 0, 0, 1, 0, 0, 0, 1, 0}, {0, 1, 3});                            // out of range
    const test::Mesh mesh = test::plane_z(1.f);
    EXPECT_THROW(SceneGeometry::create(mesh.view(), nullptr), std::invalid_argument);
}

}  // namespace
}  // namespace oc
