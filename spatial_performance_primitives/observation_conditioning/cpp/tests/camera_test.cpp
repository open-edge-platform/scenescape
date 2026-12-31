// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include <gtest/gtest.h>

#include <limits>
#include <stdexcept>

#include "detail/camera.hpp"
#include "support/fixtures.hpp"

namespace oc {
namespace {

using detail::make_camera_geometry;
using detail::pixel_index;
using detail::pixel_ray;
using detail::Vec3d;

constexpr double kNaN = std::numeric_limits<double>::quiet_NaN();

TEST(Camera, PixelRayThroughThePrincipalPointIsTheOpticalAxis) {
    const auto camera = make_camera_geometry(test::tiny_camera());
    EXPECT_EQ(pixel_ray(camera, 1, 1), (Vec3d{0.0, 0.0, 1.0}));
    const Vec3d corner = pixel_ray(camera, 0, 0);
    EXPECT_NEAR(detail::norm(corner), 1.0, 1e-15);
    EXPECT_LT(corner[0], 0.0);
    EXPECT_LT(corner[1], 0.0);
}

TEST(Camera, PixelIndexRoundsHalfToEvenAsNumPy) {
    const auto camera = make_camera_geometry(test::tiny_camera());  // x = X/Z + 1, y = Y/Z + 1
    EXPECT_EQ(pixel_index(camera, {0.5, 0.0, 1.0}), 1u * 3 + 2);    // 1.5 -> 2
    EXPECT_EQ(pixel_index(camera, {-0.5, 0.0, 1.0}), 1u * 3 + 0);   // 0.5 -> 0
    EXPECT_EQ(pixel_index(camera, {0.0, 0.5, 1.0}), 2u * 3 + 1);    // y 1.5 -> 2
}

TEST(Camera, PixelIndexRejectsPointsBehindOutOfFrameOrNonFinite) {
    const auto camera = make_camera_geometry(test::tiny_camera());
    EXPECT_FALSE(pixel_index(camera, {0.0, 0.0, -1.0}));
    EXPECT_FALSE(pixel_index(camera, {0.0, 0.0, 0.0}));
    EXPECT_FALSE(pixel_index(camera, {100.0, 0.0, 5.0}));
    EXPECT_FALSE(pixel_index(camera, {1.6, 0.0, 1.0}));  // x 2.6 -> 3 == width
    EXPECT_FALSE(pixel_index(camera, {kNaN, 0.0, 1.0}));
    EXPECT_FALSE(pixel_index(camera, {1e300, 0.0, 1e-300}));
}

void expect_inverse_undoes_the_pose(const detail::CameraGeometry& camera) {
    for (int i = 0; i < 4; ++i) {
        for (int j = 0; j < 4; ++j) {
            double value = 0;
            for (int k = 0; k < 4; ++k) {
                value += camera.pose_inv[4 * i + k] * camera.pose[4 * k + j];
            }
            EXPECT_NEAR(value, i == j ? 1.0 : 0.0, 1e-14);
        }
    }
    // A pixel's ray, followed back, lands on the same pixel.
    const Vec3d ray = pixel_ray(camera, 17, 50);
    const Vec3d point = {camera.origin[0] + 7 * ray[0], camera.origin[1] + 7 * ray[1], camera.origin[2] + 7 * ray[2]};
    EXPECT_EQ(pixel_index(camera, point), 50u * 96 + 17);
}

TEST(Camera, InverseUndoesARigidPose) {
    expect_inverse_undoes_the_pose(make_camera_geometry(test::look_at({-6, 0, 4}, {2, 0, 0.5}, 96, 72, 80)));
}

TEST(Camera, InverseUndoesAScaledPose) {
    // The Observation Processor's pose_mat = [R | t] · diag(scale, 1) for a camera `scale`.
    CameraModel model = test::look_at({-6, 0, 4}, {2, 0, 0.5}, 96, 72, 80);
    const double scale[3] = {2.0, 0.5, 1.5};
    for (int row = 0; row < 3; ++row) {
        for (int col = 0; col < 3; ++col) {
            model.pose[4 * row + col] *= scale[col];
        }
    }
    expect_inverse_undoes_the_pose(make_camera_geometry(model));
}

TEST(Camera, ProvidedInversesAreUsedAsGiven) {
    CameraModel model = test::tiny_camera();
    model.K_inv = std::array<double, 9>{1, 0, -1, 0, 1, -1, 0, 0, 1};
    model.pose_inv = model.pose;
    const auto camera = make_camera_geometry(model);
    EXPECT_EQ(camera.K_inv, *model.K_inv);
    EXPECT_EQ(camera.pose_inv, *model.pose_inv);
}

TEST(Camera, RejectsInvalidCameras) {
    const auto rejects = [](auto mutate) {
        CameraModel model = test::tiny_camera();
        mutate(model);
        EXPECT_THROW(make_camera_geometry(model), std::invalid_argument);
    };
    rejects([](CameraModel& m) { m.width = 0; });
    rejects([](CameraModel& m) { m.height = 0; });
    rejects([](CameraModel& m) { m.K[0] = kNaN; });
    rejects([](CameraModel& m) { m.K = {1, 0, 0, 2, 0, 0, 0, 0, 1}; });   // singular
    rejects([](CameraModel& m) { m.pose[0] = m.pose[1] = m.pose[2] = 0.0; });  // singular pose
    rejects([](CameraModel& m) { m.pose[14] = 0.5; });                     // bottom row
    rejects([](CameraModel& m) { m.pose[3] = std::numeric_limits<double>::infinity(); });
    rejects([](CameraModel& m) { m.K_inv = std::array<double, 9>{kNaN}; });
}

TEST(Camera, FromFgUsesTheIntrinsicsImageSize) {
    const fg::Intrinsics intrinsics(500.f, 400.f, 320.f, 240.f, 640.f, 480.f);
    const float pose[16] = {1, 0, 0, 1, 0, 1, 0, 2, 0, 0, 1, 3, 0, 0, 0, 1};
    const CameraModel camera = CameraModel::from_fg(intrinsics, pose);
    EXPECT_EQ(camera.K, (std::array<double, 9>{500, 0, 320, 0, 400, 240, 0, 0, 1}));
    EXPECT_EQ(camera.width, 640u);
    EXPECT_EQ(camera.height, 480u);
    EXPECT_EQ(camera.pose[11], 3.0);
    EXPECT_THROW(CameraModel::from_fg(fg::Intrinsics(1, 1, 0, 0, 640.5f, 480), pose), std::invalid_argument);
    EXPECT_THROW(CameraModel::from_fg(fg::Intrinsics(1, 1, 0, 0, 0, 480), pose), std::invalid_argument);
}

}  // namespace
}  // namespace oc
