// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

// Regression against the frozen MVP baseline tests/data/mvp-original.ocb (design §5.5, §5.9):
// depth maps and ray casts against Open3D, condition() against AmodalReasoner.generate.

#include <gtest/gtest.h>

#include <cmath>
#include <cstdio>
#include <memory>
#include <string>
#include <vector>

#include "observation_conditioning/amodal_reasoner.hpp"
#include "observation_conditioning/device.hpp"
#include "support/fixtures.hpp"

namespace oc {
namespace {

constexpr uint32_t kMaxUlp = 4;              // t_hit and normals vs Open3D
constexpr double kExactFraction = 0.9999;    // of map values equal to Open3D's
constexpr double kRtol = 1e-6;               // condition() vs the MVP
constexpr double kAtol = 1e-9;
constexpr double kIllConditionedBeta = -100; // below: updated_var is reported, not gated (I13)

// Open3D's Embree build stops at AVX2, so the parity runs cap the ISA there.
std::shared_ptr<Device> parity_device() {
    static const auto device = std::make_shared<Device>(DeviceOptions{"avx2"});
    return device;
}

struct Case {
    test::Scenario scenario;
    std::unique_ptr<AmodalReasoner> reasoner;
};

Case build(const std::string& name) {
    Case c{test::load_scenario(test::baseline(), name), nullptr};
    c.reasoner = std::make_unique<AmodalReasoner>(SceneGeometry::create(c.scenario.mesh, parity_device()),
                                                  c.scenario.camera, test::kUp,
                                                  DepthMapOptions{.num_layers = c.scenario.layers});
    return c;
}

const test::Array& stored(const std::string& name, const char* key) {
    return test::baseline().at("s/" + name + "/" + key);
}

/// numpy.allclose-style comparison that also accepts equal infinities and two NaNs.
bool close(double actual, double expected, double rtol = kRtol, double atol = kAtol) {
    if (std::isnan(expected) || std::isnan(actual)) {
        return std::isnan(expected) && std::isnan(actual);
    }
    if (std::isinf(expected) || std::isinf(actual)) {
        return actual == expected;
    }
    return std::abs(actual - expected) <= atol + rtol * std::abs(expected);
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
    const DepthMap& map = c.reasoner->depth_map();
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
    const DepthMap& map = c.reasoner->depth_map();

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

TEST_P(Corpus, ConditionMatchesTheMvp) {
    const std::string& name = GetParam();
    const Case c = build(name);
    const auto& obs = c.scenario.observations;
    std::vector<ConditionedDepth> out(obs.size());
    std::vector<DecisionTrace> trace(obs.size());
    ASSERT_EQ(c.reasoner->condition(obs.data(), obs.size(), out.data(), trace.data(), c.scenario.origins.data()),
              Status::Ok);

    const auto depth = stored(name, "out/depth").as<double>();
    const auto var = stored(name, "out/var").as<double>();
    const auto flags = stored(name, "dec/flags").as<uint16_t>();
    const auto angle = stored(name, "dec/signed_angle").as<double>();
    const auto fraction = stored(name, "dec/total_occ_fraction").as<double>();
    const auto occ_pre = stored(name, "dec/occlusion_pre").as<double>();
    const auto wall_pre = stored(name, "dec/wall_pre").as<double>();
    const auto occ_post = stored(name, "dec/occlusion_post").as<double>();
    const auto wall_post = stored(name, "dec/wall_post").as<double>();
    ASSERT_EQ(depth.size(), obs.size());

    size_t bit_exact = 0;
    size_t ill_conditioned = 0;
    double max_rel_depth = 0;
    double max_rel_var = 0;
    for (size_t i = 0; i < obs.size(); ++i) {
        const DecisionTrace& t = trace[i];
        SCOPED_TRACE(name + " object " + std::to_string(i));
        EXPECT_EQ(t.flags, flags[i]) << "signed angle " << angle[i] << " vs " << t.signed_angle;
        EXPECT_TRUE(close(out[i].depth, depth[i])) << out[i].depth << " vs " << depth[i];
        if (t.beta >= kIllConditionedBeta || std::isnan(t.beta)) {
            EXPECT_TRUE(close(out[i].variance, var[i])) << out[i].variance << " vs " << var[i];
        } else {
            ++ill_conditioned;
        }
        EXPECT_TRUE(close(t.signed_angle, angle[i]));
        EXPECT_TRUE(close(t.total_occ_fraction, fraction[i]));
        EXPECT_TRUE(close(t.occlusion_pre, occ_pre[i]));
        EXPECT_TRUE(close(t.wall_pre, wall_pre[i]));
        EXPECT_TRUE(close(t.occlusion_post, occ_post[i]));
        EXPECT_TRUE(close(t.wall_post, wall_post[i]));
        bit_exact += out[i].depth == depth[i] && out[i].variance == var[i];
        if (depth[i] != 0) {
            max_rel_depth = std::max(max_rel_depth, std::abs(out[i].depth - depth[i]) / std::abs(depth[i]));
        }
        if (var[i] != 0 && t.beta >= kIllConditionedBeta) {
            max_rel_var = std::max(max_rel_var, std::abs(out[i].variance - var[i]) / std::abs(var[i]));
        }
    }
    std::printf("[ corpus   ] %-24s objects %4zu  bit-exact %4zu  max rel depth %.1e  var %.1e  beta<-100 %zu\n",
                name.c_str(), obs.size(), bit_exact, max_rel_depth, max_rel_var, ill_conditioned);
    RecordProperty("bit_exact", std::to_string(bit_exact) + "/" + std::to_string(obs.size()));
}

INSTANTIATE_TEST_SUITE_P(Baseline, Corpus, ::testing::ValuesIn(test::scenario_names(test::baseline())),
                         [](const ::testing::TestParamInfo<std::string>& param) { return param.param; });

}  // namespace
}  // namespace oc
