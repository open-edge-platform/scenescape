// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include <gtest/gtest.h>

#include "track_transform.hpp"

#include <array>
#include <cmath>

namespace tracker {
namespace {

Track makeTrack() {
    Track track{};
    track.id = "child-track";
    track.translation = {1.0, 2.0, 0.5};
    track.velocity = {1.0, 0.0, 0.0};
    track.angular_velocity = {0.0, 0.0, 0.3};
    track.size = {0.5, 0.6, 1.8};
    track.rotation = {0.0, 0.0, 0.0, 1.0};
    track.confidence = 0.9;
    return track;
}

void expectNear(const std::array<double, 3>& actual, const std::array<double, 3>& expected) {
    for (size_t i = 0; i < 3; ++i) {
        EXPECT_NEAR(actual[i], expected[i], 1e-9) << "index " << i;
    }
}

TEST(TrackTransformTest, IdentityPoseKeepsTrack) {
    const auto track = makeTrack();

    const auto result = transform_track(track, CameraExtrinsics{});

    expectNear(result.translation, track.translation);
    expectNear(result.velocity, track.velocity);
    EXPECT_NEAR(result.rotation[3], 1.0, 1e-9);
    EXPECT_EQ(result.id, track.id);
}

TEST(TrackTransformTest, TranslationOnlyShiftsPositionNotVelocity) {
    CameraExtrinsics pose;
    pose.translation = {10.0, -2.0, 1.0};

    const auto result = transform_track(makeTrack(), pose);

    expectNear(result.translation, {11.0, 0.0, 1.5});
    expectNear(result.velocity, {1.0, 0.0, 0.0});
}

TEST(TrackTransformTest, YawAndScaleMovePositionVelocityAndRotation) {
    CameraExtrinsics pose;
    pose.rotation = {0.0, 0.0, 90.0};
    pose.scale = {2.0, 2.0, 2.0};
    pose.translation = {1.0, 1.0, 0.0};

    const auto result = transform_track(makeTrack(), pose);

    // Rz(90) maps (1, 2, 0.5) to (-2, 1, 0.5); scale 2; then translation.
    expectNear(result.translation, {-3.0, 3.0, 1.0});
    expectNear(result.velocity, {0.0, 2.0, 0.0});
    // Pure rotation of 90 degrees about z: [0, 0, sin(45), cos(45)].
    EXPECT_NEAR(result.rotation[2], std::sqrt(0.5), 1e-9);
    EXPECT_NEAR(result.rotation[3], std::sqrt(0.5), 1e-9);
}

TEST(TrackTransformTest, KeepsSizeAngularVelocityAndConfidence) {
    CameraExtrinsics pose;
    pose.rotation = {0.0, 0.0, 90.0};
    pose.scale = {2.0, 2.0, 2.0};
    const auto track = makeTrack();

    const auto result = transform_track(track, pose);

    expectNear(result.size, track.size);
    expectNear(result.angular_velocity, track.angular_velocity);
    EXPECT_EQ(result.confidence, track.confidence);
}

TEST(TrackTransformTest, ComposesPoseRotationWithChildRotation) {
    CameraExtrinsics pose;
    pose.rotation = {0.0, 0.0, 90.0};
    auto track = makeTrack();
    track.rotation = {0.0, 0.0, std::sqrt(0.5), std::sqrt(0.5)}; // child yaw 90

    const auto result = transform_track(track, pose);

    // 90 + 90 degrees of yaw: [0, 0, 1, 0] up to sign.
    EXPECT_NEAR(std::abs(result.rotation[2]), 1.0, 1e-9);
    EXPECT_NEAR(result.rotation[3], 0.0, 1e-9);
}

// Half turns about each axis exercise every branch of the matrix-to-quaternion conversion.
TEST(TrackTransformTest, HalfTurnAboutEachAxisGivesTheMatchingQuaternion) {
    const std::array<std::array<double, 3>, 3> eulers = {
        {{180.0, 0.0, 0.0}, {0.0, 180.0, 0.0}, {0.0, 0.0, 180.0}}};
    for (size_t axis = 0; axis < 3; ++axis) {
        CameraExtrinsics pose;
        pose.rotation = eulers[axis];

        const auto result = transform_track(makeTrack(), pose);

        for (size_t i = 0; i < 4; ++i) {
            const double expected = i == axis ? 1.0 : 0.0;
            EXPECT_NEAR(std::abs(result.rotation[i]), expected, 1e-9)
                << "axis " << axis << " component " << i;
        }
    }
}

TEST(TrackTransformTest, DegenerateChildRotationIsTreatedAsIdentity) {
    CameraExtrinsics pose;
    pose.rotation = {0.0, 0.0, 90.0};
    auto track = makeTrack();
    track.rotation = {0.0, 0.0, 0.0, 0.0};

    const auto result = transform_track(track, pose);

    EXPECT_NEAR(result.rotation[2], std::sqrt(0.5), 1e-9);
    EXPECT_NEAR(std::abs(result.rotation[3]), std::sqrt(0.5), 1e-9);
}

} // namespace
} // namespace tracker
