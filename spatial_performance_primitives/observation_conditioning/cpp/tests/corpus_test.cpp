// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

// Regression against the frozen MVP baseline tests/data/mvp-original.ocb (design §5.5, §5.9):
// depth maps and ray casts against Open3D.

#include <gtest/gtest.h>

#include <cmath>
#include <cstdio>
#include <memory>
#include <string>
#include <vector>

#include "observation_conditioning/depth_map.hpp"
#include "observation_conditioning/device.hpp"
#include "support/fixtures.hpp"

namespace oc {
namespace {

constexpr uint32_t kMaxUlp = 4;              // t_hit and normals vs Open3D
constexpr double kExactFraction = 0.9999;    // of map values equal to Open3D's

// Open3D's Embree build stops at AVX2, so the parity runs cap the ISA there.
std::shared_ptr<Device> parity_device() {
    static const auto device = std::make_shared<Device>(DeviceOptions{"avx2"});
    return device;
}

struct Case {
    test::Scenario scenario;
    std::unique_ptr<DepthMap> map;
};

Case build(const std::string& name) {
    Case c{test::load_scenario(test::baseline(), name), nullptr};
    c.map = std::make_unique<DepthMap>(SceneGeometry::create(c.scenario.mesh, parity_device()), c.scenario.camera,
                                       DepthMapOptions{.num_layers = c.scenario.layers});
    return c;
}

const test::Array& stored(const std::string& name, const char* key) {
    return test::baseline().at("s/" + name + "/" + key);
}

struct UlpStats {
    size_t total = 0;
    size_t exact = 0;
    uint32_t max_ulp = 0;

    void add(float actual, float expected) {
        const uint32_t ulp = test::ulp_distance(actual, expected);
        ++total;
        exact += ulp == 0;
        max_ulp = std::max(max_ulp, ulp);
    }
    void expect_parity(const char* what) const {
        EXPECT_LE(max_ulp, kMaxUlp) << what;
        EXPECT_GE(static_cast<double>(exact), kExactFraction * static_cast<double>(total)) << what;
    }
};

class Corpus : public ::testing::TestWithParam<std::string> {};

TEST_P(Corpus, DepthMapsMatchOpen3D) {
    const std::string& name = GetParam();
    const Case c = build(name);
    const DepthMap& map = *c.map;
    const test::Array& t_ref = stored(name, "map/t_hit");
    const auto t_values = t_ref.as<float>();
    const auto n_values = stored(name, "map/normals").as<float>();
    const size_t rows = t_ref.shape[0];
    const size_t cols = t_ref.shape[1];
    const size_t layers = c.scenario.layers;
    const size_t stride = c.scenario.map_stride;
    ASSERT_EQ(t_values.size(), rows * cols * layers);
    UlpStats t_hit;
    UlpStats normals;
    for (size_t r = 0; r < rows; ++r) {
        for (size_t col = 0; col < cols; ++col) {
            for (size_t layer = 0; layer < layers; ++layer) {
                const size_t slot = ((r * stride) * map.width() + col * stride) * layers + layer;
                const size_t ref = (r * cols + col) * layers + layer;
                t_hit.add(map.t_hit_map()[slot], t_values[ref]);
                for (size_t k = 0; k < 3; ++k) {
                    normals.add(map.normal_map()[3 * slot + k], n_values[3 * ref + k]);
                }
            }
        }
    }
    t_hit.expect_parity("t_hit map");
    normals.expect_parity("normal map");
    RecordProperty("map_exact", std::to_string(t_hit.exact) + "/" + std::to_string(t_hit.total));
}

TEST_P(Corpus, QueryAndCastMatchTheMvp) {
    const std::string& name = GetParam();
    const Case c = build(name);
    const DepthMap& map = *c.map;

    const auto points = stored(name, "query/points").as<double>();
    const auto q_t = stored(name, "query/t_hit").as<double>();
    const auto q_n = stored(name, "query/normals").as<double>();
    const size_t n = points.size() / 3;
    std::vector<double> t_hit(n * map.layers());
    std::vector<double> normals(3 * n * map.layers());
    map.query(points.data(), n, t_hit.data(), normals.data());
    ASSERT_EQ(t_hit.size(), q_t.size());
    UlpStats query;
    for (size_t i = 0; i < t_hit.size(); ++i) {
        query.add(static_cast<float>(t_hit[i]), static_cast<float>(q_t[i]));
    }
    for (size_t i = 0; i < normals.size(); ++i) {
        query.add(static_cast<float>(normals[i]), static_cast<float>(q_n[i]));
    }
    query.expect_parity("query");

    const auto origins = stored(name, "cast/origins").as<float>();
    const auto dirs = stored(name, "cast/dirs").as<float>();
    const auto c_t = stored(name, "cast/t_hit").as<float>();
    const auto c_n = stored(name, "cast/normals").as<float>();
    std::vector<float> cast_t(c_t.size());
    std::vector<float> cast_n(c_n.size());
    map.cast(origins.data(), false, dirs.data(), cast_t.size(), cast_t.data(), cast_n.data());
    UlpStats cast;
    for (size_t i = 0; i < cast_t.size(); ++i) {
        cast.add(cast_t[i], c_t[i]);
    }
    for (size_t i = 0; i < cast_n.size(); ++i) {
        cast.add(cast_n[i], c_n[i]);
    }
    cast.expect_parity("cast");
}

INSTANTIATE_TEST_SUITE_P(Baseline, Corpus, ::testing::ValuesIn(test::scenario_names(test::baseline())),
                         [](const ::testing::TestParamInfo<std::string>& param) { return param.param; });

}  // namespace
}  // namespace oc
