// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include "positioning_sources.hpp"
#include "ptz_test_utils.hpp"

#include <gtest/gtest.h>

namespace tracker::ptz {
namespace {

TEST(PositionedSourcesTest, ListsOnlyPtzCamerasInSceneOrder) {
    const std::vector<Scene> scenes = {
        test::scene({test::camera("static", false), test::camera("ptz-a", true)}),
        test::scene({test::camera("ptz-b", true)}, "scene-2")};
    const auto sources = positionedSources(scenes, {});
    ASSERT_EQ(sources.size(), 2u);
    EXPECT_EQ(sources[0].source_id, "ptz-a");
    EXPECT_EQ(sources[0].scene_uid, test::kSceneUid);
    EXPECT_EQ(sources[1].source_id, "ptz-b");
    EXPECT_EQ(sources[1].scene_uid, "scene-2");
}

TEST(PositionedSourcesTest, ResolverComesFromTheManifestAndIsEmptyWhenMissing) {
    const std::vector<Scene> scenes = {
        test::scene({test::camera("assigned", true), test::camera("unassigned", true)})};
    const auto sources = positionedSources(
        scenes, {{"assigned", test::kResolverId}, {"not-in-any-scene", "other-resolver"}});
    ASSERT_EQ(sources.size(), 2u);
    EXPECT_EQ(sources[0].resolver_id, test::kResolverId);
    EXPECT_FALSE(sources[1].resolver_id.has_value());
}

TEST(PositionedSourcesTest, ExpectedFrameAndCalibrationPinTheSceneAndCalibration) {
    const std::vector<Scene> scenes = {test::scene(
        {test::camera("pinned", true), test::camera("unpinned", true, std::nullopt)}, "scene-7")};
    const auto sources = positionedSources(scenes, {});
    ASSERT_EQ(sources.size(), 2u);
    EXPECT_EQ(sources[0].expected_frame_id, "scene:scene-7");
    EXPECT_EQ(sources[0].expected_calibration_version, test::kCalibration);
    EXPECT_FALSE(sources[1].expected_calibration_version.has_value());
}

TEST(PositionedSourcesTest, KeepsTheStaticCameraForHomePoseAndProjection) {
    const std::vector<Scene> scenes = {test::scene({test::camera("ptz-a", true)})};
    const auto sources = positionedSources(scenes, {});
    ASSERT_EQ(sources.size(), 1u);
    EXPECT_EQ(sources[0].camera.uid, "ptz-a");
    EXPECT_EQ(sources[0].camera.extrinsics.translation,
              scenes[0].cameras[0].extrinsics.translation);
    EXPECT_DOUBLE_EQ(sources[0].camera.intrinsics.fx, 500.0);
}

TEST(PositionedSourcesTest, NoPtzCamerasMeansNoSources) {
    const std::vector<Scene> scenes = {test::scene({test::camera("static", false)})};
    EXPECT_TRUE(positionedSources(scenes, {{"static", test::kResolverId}}).empty());
}

} // namespace
} // namespace tracker::ptz
