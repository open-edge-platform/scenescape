// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

// Links the shipped shared library through its public headers only.

#include <gtest/gtest.h>

#include <vector>

#include <observation_conditioning/depth_map.hpp>

TEST(SharedLibrary, BakesAndQueriesThroughThePublicApi) {
    const std::vector<float> vertices = {-10, -10, 30, 10, -10, 30, 10, 10, 30, -10, 10, 30};
    const std::vector<uint32_t> indices = {0, 1, 2, 0, 2, 3};
    const auto geometry = oc::SceneGeometry::create({vertices, indices});

    const fg::Intrinsics intrinsics(1.f, 1.f, 1.f, 1.f, 3.f, 3.f);
    const float pose[16] = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1};
    const oc::DepthMap map(geometry, oc::CameraModel::from_fg(intrinsics, pose));
    ASSERT_EQ(map.t_hit_map().size(), 9u);
    const double point[] = {0, 0, 40};
    double t_hit = 0;
    double normal[3];
    map.query(point, 1, &t_hit, normal);
    EXPECT_NEAR(t_hit, 30.0, 1e-5);
}
