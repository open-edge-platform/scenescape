// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include <gtest/gtest.h>

#include <cmath>
#include <limits>

#include "detail/depth_map_impl.hpp"
#include "detail/stages.hpp"
#include "detail/truncnorm.hpp"
#include "observation_conditioning/constants.hpp"
#include "support/fixtures.hpp"

namespace oc {
namespace {

using namespace detail;
using namespace detail::vector_ops;

const Vec3d kUpVec = {0, 0, 1};

TEST(Stages, PairwiseSumFollowsNumPysOrder) {
    const double three[] = {1e16, 1.0, -1e16};
    EXPECT_EQ(pairwise_sum(three), 0.0);  // ((1e16 + 1) - 1e16): sequential below 8
    // Eight values: the pairwise tree ((r0 + r1) + (r2 + r3)) + (...) gives 0, a sequential sum 1.
    const double eight[] = {1e16, 1.0, -1e16, 1.0, 0, 0, 0, 0};
    EXPECT_EQ(pairwise_sum(eight), 0.0);
    const double eleven[] = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11};
    EXPECT_EQ(pairwise_sum(eleven), 66.0);
}

TEST(Stages, RayFrameIsOrthonormalWithAHorizontalSecondAxis) {
    const Vec3f ray = {0.6f, 0.0f, -0.8f};
    const RayFrame f = ray_frame(ray, kUpVec);
    EXPECT_NEAR(norm(f.e1), 1.0, 1e-7);
    EXPECT_NEAR(norm(f.e2), 1.0, 1e-15);
    EXPECT_NEAR(norm(f.e3), 1.0, 1e-7);
    EXPECT_NEAR(dot(f.e1, f.e2), 0.0, 1e-15);
    EXPECT_NEAR(dot(f.e1, f.e3), 0.0, 1e-15);
    EXPECT_EQ(f.e2[2], 0.0);  // r × up is horizontal
}

TEST(Stages, RayFrameFallsBackToTheXAxisForAVerticalRay) {
    const RayFrame f = ray_frame(Vec3f{0, 0, -1}, kUpVec);
    EXPECT_EQ(f.e2, (Vec3d{0, -1, 0}));  // normalize((0, 0, -1) × (1, 0, 0))
    EXPECT_EQ(f.e3, (Vec3d{-1, 0, 0}));
}

TEST(Stages, FrameVariancesRecoverTheRayFrameSigmas) {
    const auto o = test::observation({0, 0, 3}, {4, 1, 0.5}, 0.3, 0.15, 0.45);
    const Vec3d v = frame_variances(ray_frame({o.ray[0], o.ray[1], o.ray[2]}, kUpVec), std::span<const float, 9>(o.Sigma));
    EXPECT_NEAR(v[0], 0.09, 1e-6);
    EXPECT_NEAR(v[1], 0.0225, 1e-6);
    EXPECT_NEAR(v[2], 0.2025, 1e-6);
}

TEST(Stages, FreeSpaceAndNaiveOcclusion) {
    constexpr double inf = kInf;
    EXPECT_TRUE(free_3d(inf, inf, 5.f));
    EXPECT_TRUE(free_3d(6.0, 7.0, 5.f));
    EXPECT_FALSE(free_3d(4.0, inf, 5.f));
    // sigma_d = 1 -> threshold 0.1.
    EXPECT_EQ(naive_occlusion(1.0, 4.0, 4.05, 5.f, false), 4.0);  // lower probe hits nearer than expected
    EXPECT_EQ(naive_occlusion(1.0, 5.0, 6.0, 5.f, false), 6.0);   // 2.1σ probe jumps beyond
    EXPECT_EQ(naive_occlusion(1.0, 4.0, 6.0, 5.f, false), 4.0);   // both: the nearer (fmin)
    EXPECT_TRUE(std::isnan(naive_occlusion(1.0, 5.0, 5.05, 5.f, false)));
    EXPECT_TRUE(std::isnan(naive_occlusion(1.0, 4.0, 6.0, 5.f, true)));
    EXPECT_TRUE(std::isinf(naive_occlusion(1.0, 5.0, inf, 5.f, false)));  // a miss: inf, "not occluded"
}

TEST(Stages, SignedWallAngleNeedsANormalPointingAwayFromTheCamera) {
    const Vec3d ray = {1, 0, 0};
    EXPECT_DOUBLE_EQ(signed_wall_angle({1, 0, 0}, ray, kUpVec), 90.0);    // back-facing wall: in band
    EXPECT_DOUBLE_EQ(signed_wall_angle({-1, 0, 0}, ray, kUpVec), -90.0);  // camera-facing wall (I5)
    EXPECT_DOUBLE_EQ(signed_wall_angle({0, 0, 1}, ray, kUpVec), 0.0);     // floor
    EXPECT_TRUE(std::isnan(signed_wall_angle({kNaN, kNaN, kNaN}, ray, kUpVec)));
}

TEST(Stages, UpdatePassesThroughWithoutBoundsOrInFreeSpace) {
    const auto none = update_depth(5.f, 0.04, kNaN, kNaN, false);
    EXPECT_EQ(none.depth.depth, 5.0);
    EXPECT_EQ(none.depth.variance, 0.04);
    EXPECT_EQ(none.flags, 0);
    const auto free = update_depth(5.f, 0.04, 4.0, 7.0, true);
    EXPECT_EQ(free.depth.depth, 5.0);
    EXPECT_EQ(free.flags & UPDATED, 0);
    EXPECT_NE(free.flags & OCCLUDED, 0);
}

TEST(Stages, UpdateTruncatesAtTheOccluderAfterInflation) {
    // innovation 1, sigma_d² 0.04: inflation (1 - 0.04) / 2 = 0.48, var_pre 0.52.
    const auto u = update_depth(5.f, 0.04, 4.0, kNaN, false);
    const auto expected = truncnorm_mv((4.0 - 5.0) / std::sqrt(0.52), kInf, 5.0, std::sqrt(0.52));
    EXPECT_EQ(u.depth.depth, expected.mean);
    EXPECT_EQ(u.depth.variance, expected.var);
    EXPECT_EQ(u.flags, OCCLUDED | UPDATED);
    EXPECT_TRUE(std::isinf(u.beta));
}

TEST(Stages, UpdateTruncatesAtAWallAndDropsTheOccludersFace) {
    const auto wall = update_depth(5.f, 0.04, kNaN, 5.2, false);
    EXPECT_EQ(wall.flags, UPDATED);
    EXPECT_LT(wall.depth.depth, 5.0);
    EXPECT_DOUBLE_EQ(wall.beta, (5.2 - 5.0) / 0.2);
    const auto face = update_depth(5.f, 0.04, 4.0, 4.05, false);  // wall within 0.1 m of the occluder
    EXPECT_EQ(face.flags, OCCLUDED | WALL_DROPPED | UPDATED);
    EXPECT_EQ(face.depth.depth, update_depth(5.f, 0.04, 4.0, kNaN, false).depth.depth);
}

TEST(Stages, CrossedBoundsFallBackToTheMidpoint) {
    const ConditionedDepth d = truncated_moments(5.0, 0.3, 6.0, 4.0);
    EXPECT_EQ(d.depth, 5.0);
    EXPECT_EQ(d.variance, 0.3);
}

TEST(Stages, ZeroPriorVarianceAtTheOccluderIsNaNLikeSciPy) {
    const auto u = update_depth(5.f, 0.0, 5.0, kNaN, false);  // innovation 0, var_pre 0: scale 0
    EXPECT_TRUE(std::isnan(u.depth.depth));
    EXPECT_TRUE(std::isnan(u.depth.variance));
}

class MapStages : public ::testing::Test {
protected:
    // Floor at z = 0 and a tall wall at x = 1 between the camera and x > 1.
    MapStages() {
        test::Mesh mesh = test::plane_z(0.f, 20.f);
        test::append(mesh, {{1, -6, 0, 1, 6, 0, 1, 6, 4.5f, 1, -6, 4.5f}, {0, 1, 2, 0, 2, 3}});
        map_ = std::make_unique<DepthMap>(test::geometry(mesh), test::look_at({-6, 0, 4}, {2, 0, 0.5}, 96, 72, 80));
    }
    MapLookup lookup() const { return map_->impl().lookup(); }
    std::unique_ptr<DepthMap> map_;
};

TEST_F(MapStages, ColumnBehindTheWallIsTotallyOccluded) {
    const Column hidden = total_occlusion(lookup(), {4, 0, 0.05}, {4, 0, 1.75});
    EXPECT_EQ(hidden.fraction, 1.0);
    EXPECT_TRUE(hidden.total);
    EXPECT_LT(hidden.nearest, 8.0);
    const Column visible = total_occlusion(lookup(), {0, 0, 0.05}, {0, 0, 1.75});
    EXPECT_EQ(visible.fraction, 0.0);
    EXPECT_FALSE(visible.total);
    EXPECT_TRUE(std::isinf(visible.nearest));
}

TEST_F(MapStages, SpectrumFindsTheWallAboveAnObject) {
    const Vec3d origin = {-6, 0, 4};
    const Spectrum s = wall_spectrum(lookup(), origin, {1.3, 0, 0.9}, {1.3, 0, 1.8}, kUpVec);
    EXPECT_TRUE(s.wall);
    EXPECT_LT(s.depth, norm(Vec3d{1.3, 0, 0.9} - origin));
    const Spectrum floor = wall_spectrum(lookup(), origin, {-3, 0, 0.9}, {-3, 0, 1.8}, kUpVec);
    EXPECT_FALSE(floor.wall);
    EXPECT_TRUE(std::isnan(floor.depth));
}

}  // namespace
}  // namespace oc
