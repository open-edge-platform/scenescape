// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

// Links the shipped shared library through its public headers only.

#include <gtest/gtest.h>

#include <vector>

#include <observation_conditioning/amodal_reasoner.hpp>

TEST(SharedLibrary, ConditionsThroughThePublicApi) {
    const std::vector<float> vertices = {-10, -10, 30, 10, -10, 30, 10, 10, 30, -10, 10, 30};
    const std::vector<uint32_t> indices = {0, 1, 2, 0, 2, 3};
    const auto geometry = oc::SceneGeometry::create({vertices, indices});

    const fg::Intrinsics intrinsics(1.f, 1.f, 1.f, 1.f, 3.f, 3.f);
    const float pose[16] = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1};
    const oc::AmodalReasoner reasoner(geometry, oc::CameraModel::from_fg(intrinsics, pose), {0, 0, 1});
    EXPECT_EQ(reasoner.depth_map().t_hit_map().size(), 9u);

    fg::FrustumObservation o{};
    o.Sigma[0] = o.Sigma[4] = o.Sigma[8] = 0.01f;
    o.ray[2] = 1.f;
    o.depth_est = 5.f;
    o.depth_hi = 6.f;
    oc::ConditionedDepth out{};
    oc::DecisionTrace trace{};
    ASSERT_EQ(reasoner.condition(&o, 1, &out, &trace), oc::Status::Ok);
    EXPECT_EQ(out.depth, 5.0);
    EXPECT_EQ(trace.flags, oc::FREE_3D);
}
