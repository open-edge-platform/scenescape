// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include <gtest/gtest.h>

#include <cmath>
#include <cstring>
#include <limits>
#include <stdexcept>
#include <vector>

#include "detail/camera.hpp"
#include "observation_conditioning/depth_map.hpp"
#include "support/fixtures.hpp"

namespace oc {
namespace {

constexpr float kInf = std::numeric_limits<float>::infinity();

test::Mesh planes(std::initializer_list<float> depths) {
    test::Mesh mesh;
    for (const float z : depths) {
        test::append(mesh, test::plane_z(z));
    }
    return mesh;
}

// Port of test_depth_map.py::test_depth_map_queries_center_ray_and_returns_misses_outside_image.
TEST(DepthMap, QueriesTheCentreRayAndMissesOutsideTheImage) {
    const DepthMap map(test::geometry(planes({2.f})), test::tiny_camera());
    const double points[] = {0, 0, 5, 100, 0, 5, 0, 0, -1};
    double t_hit[3];
    double normals[9];
    map.query(points, 3, t_hit, normals);
    EXPECT_NEAR(t_hit[0], 2.0, 1e-5);
    EXPECT_TRUE(std::isinf(t_hit[1]) && std::isinf(t_hit[2]));
    EXPECT_TRUE(std::isfinite(normals[0]) && std::isfinite(normals[1]) && std::isfinite(normals[2]));
    for (int k = 3; k < 9; ++k) {
        EXPECT_TRUE(std::isnan(normals[k]));
    }
}

// Port of test_depth_map.py::test_depth_map_peels_successive_surfaces_along_a_ray.
TEST(DepthMap, PeelsSuccessiveSurfacesAlongARay) {
    const DepthMap map(test::geometry(planes({2.f, 4.f})), test::tiny_camera(), {.num_layers = 2});
    EXPECT_EQ(map.layers(), 2u);
    EXPECT_EQ(map.t_hit_map().size(), 9u * 2);
    EXPECT_EQ(map.normal_map().size(), 9u * 2 * 3);
    const double point[] = {0, 0, 6};
    double t_hit[2];
    double normals[6];
    map.query(point, 1, t_hit, normals);
    EXPECT_NEAR(t_hit[0], 2.0, 2e-4);
    EXPECT_NEAR(t_hit[1], 4.0, 2e-4);
    for (const double n : normals) {
        EXPECT_TRUE(std::isfinite(n));
    }
}

TEST(DepthMap, PeelingStopsAtAMiss) {
    const DepthMap map(test::geometry(planes({2.f})), test::tiny_camera(), {.num_layers = 3});
    const auto t = map.t_hit_map();
    const auto n = map.normal_map();
    const size_t centre = 4 * 3;
    EXPECT_NEAR(t[centre], 2.f, 1e-5f);
    EXPECT_EQ(t[centre + 1], kInf);
    EXPECT_EQ(t[centre + 2], kInf);
    EXPECT_TRUE(std::isnan(n[3 * (centre + 1)]));
}

TEST(DepthMap, BakeMatchesTheAnalyticRangeToAFloor) {
    const CameraModel camera = test::look_at({-6, 0, 4}, {2, 0, 0.5}, 96, 72, 80);
    const DepthMap map(test::geometry(planes({0.f})), camera);
    const auto geometry_camera = detail::make_camera_geometry(camera);
    for (uint32_t y = 0; y < 72; y += 7) {
        for (uint32_t x = 0; x < 96; x += 5) {
            const auto dir = detail::pixel_ray(geometry_camera, x, y);
            const float t = map.t_hit_map()[y * 96 + x];
            if (dir[2] < 0) {
                EXPECT_NEAR(t, 4.0 / -dir[2], 1e-5 * t) << x << "," << y;
            } else {
                EXPECT_EQ(t, kInf);
            }
        }
    }
}

TEST(DepthMap, LayerZeroDoesNotDependOnTheLayerCount) {
    const auto geometry = test::geometry(planes({1.f, 2.f, 3.f}));
    const CameraModel camera = test::look_at({0.3, 0.1, 6}, {0, 0, 0}, 40, 30, 30);
    const DepthMap one(geometry, camera, {.num_layers = 1});
    const DepthMap four(geometry, camera, {.num_layers = 4});
    for (size_t pixel = 0; pixel < 40 * 30; ++pixel) {
        ASSERT_EQ(one.t_hit_map()[pixel], four.t_hit_map()[4 * pixel]);
        for (int k = 0; k < 3; ++k) {
            const float a = one.normal_map()[3 * pixel + k];
            const float b = four.normal_map()[12 * pixel + k];
            ASSERT_TRUE(a == b || (std::isnan(a) && std::isnan(b)));
        }
    }
}

TEST(SceneGeometry, CastFollowsOpen3DConventions) {
    const auto geometry = test::geometry(planes({0.f}));
    const float origins[] = {0.5f, 0.5f, 3.f, 50.f, 50.f, 3.f};
    const float dirs[] = {0, 0, -1, 0, 0, -1};
    float t_hit[2];
    float normals[6];
    geometry->cast(origins, false, dirs, 2, t_hit, normals);
    EXPECT_FLOAT_EQ(t_hit[0], 3.f);
    EXPECT_EQ((std::vector<float>(normals, normals + 3)), (std::vector<float>{0, 0, 1}));  // Ng, CCW
    EXPECT_EQ(t_hit[1], kInf);
    EXPECT_EQ((std::vector<float>(normals + 3, normals + 6)), (std::vector<float>{0, 0, 0}));  // miss: 0

    geometry->cast(origins, true, dirs, 2, t_hit, normals);  // one origin for both rays
    EXPECT_FLOAT_EQ(t_hit[0], 3.f);
    EXPECT_FLOAT_EQ(t_hit[1], 3.f);
}

TEST(DepthMap, CastIsTheGeometryCast) {
    const auto geometry = test::geometry(planes({0.f, 1.f}));
    const DepthMap map(geometry, test::tiny_camera());
    const float origins[] = {0.5f, 0.5f, 3.f, 50.f, 50.f, 3.f};
    const float dirs[] = {0, 0, -1, 0.6f, 0, -0.8f};
    float expected_t[2];
    float expected_n[6];
    float t_hit[2];
    float normals[6];
    geometry->cast(origins, false, dirs, 2, expected_t, expected_n);
    map.cast(origins, false, dirs, 2, t_hit, normals);
    EXPECT_EQ(0, std::memcmp(t_hit, expected_t, sizeof t_hit));
    EXPECT_EQ(0, std::memcmp(normals, expected_n, sizeof normals));
}

TEST(DepthMap, BakeDoesNotDependOnTheThreadCount) {
    const auto geometry = test::geometry(planes({0.f, 1.f}));
    const CameraModel camera = test::look_at({-6, 0, 4}, {2, 0, 0.5}, 200, 150, 160);
    const DepthMap parallel(geometry, camera, {.num_layers = 2});
    const DepthMap serial(geometry, camera, {.num_layers = 2}, {.max_threads = 1});
    ASSERT_EQ(parallel.t_hit_map().size(), serial.t_hit_map().size());
    EXPECT_EQ(0, std::memcmp(parallel.t_hit_map().data(), serial.t_hit_map().data(), parallel.t_hit_map().size_bytes()));
    EXPECT_EQ(0, std::memcmp(parallel.normal_map().data(), serial.normal_map().data(), parallel.normal_map().size_bytes()));
}

TEST(DepthMap, RejectsZeroLayersOversizeMapsAndNullGeometry) {
    const auto geometry = test::geometry(planes({1.f}));
    EXPECT_THROW(DepthMap(geometry, test::tiny_camera(), {.num_layers = 0}), std::invalid_argument);
    EXPECT_THROW(DepthMap(geometry, test::tiny_camera(), {.num_layers = 1, .max_map_bytes = 9 * 16 - 1}),
                 std::invalid_argument);
    EXPECT_NO_THROW(DepthMap(geometry, test::tiny_camera(), {.num_layers = 1, .max_map_bytes = 9 * 16}));
    EXPECT_THROW(DepthMap(nullptr, test::tiny_camera()), std::invalid_argument);
    CameraModel bad = test::tiny_camera();
    bad.width = 0;
    EXPECT_THROW(DepthMap(geometry, bad), std::invalid_argument);
}

TEST(DepthMap, IsMovableAndKeepsItsGeometryAlive) {
    DepthMap map(test::geometry(planes({2.f})), test::tiny_camera());  // the only geometry owner
    const DepthMap moved(std::move(map));
    EXPECT_EQ(moved.width(), 3u);
    EXPECT_EQ(moved.height(), 3u);
    EXPECT_EQ(moved.geometry().num_triangles(), 2u);
    const float origin[] = {0, 0, 0};
    const float dir[] = {0, 0, 1};
    float t;
    float n[3];
    moved.cast(origin, true, dir, 1, &t, n);
    EXPECT_FLOAT_EQ(t, 2.f);
}

}  // namespace
}  // namespace oc
