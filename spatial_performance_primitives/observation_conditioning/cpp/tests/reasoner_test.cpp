// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include <gtest/gtest.h>

#include <cmath>
#include <limits>
#include <stdexcept>
#include <vector>

#include "observation_conditioning/amodal_reasoner.hpp"
#include "support/fixtures.hpp"

namespace oc {
namespace {

constexpr float kNaNf = std::numeric_limits<float>::quiet_NaN();

AmodalReasoner tiny_reasoner(float plane_z) {
    return {test::geometry(test::plane_z(plane_z)), test::tiny_camera(), test::kUp};
}

fg::FrustumObservation forward_observation() {
    fg::FrustumObservation o{};
    o.Sigma[0] = o.Sigma[4] = o.Sigma[8] = 0.01f;
    o.ray[2] = 1.f;
    o.depth_est = 5.f;
    o.depth_lo = 4.f;
    o.depth_hi = 6.f;
    return o;
}

// Port of test_depth_map.py::test_amodal_reasoner_preserves_free_space_depth_gaussian.
TEST(AmodalReasoner, PreservesAFreeSpaceDepthGaussian) {
    const AmodalReasoner reasoner = tiny_reasoner(30.f);
    const fg::FrustumObservation o = forward_observation();
    const double origin[] = {0, 0, 0};
    ConditionedDepth out{};
    DecisionTrace trace{};
    ASSERT_EQ(reasoner.condition(&o, 1, &out, &trace, origin), Status::Ok);
    EXPECT_EQ(out.depth, 5.0);
    EXPECT_EQ(out.variance, static_cast<double>(0.01f));
    EXPECT_EQ(trace.flags, FREE_3D);
}

TEST(AmodalReasoner, RejectsNullPointersAndNonFiniteInputWithoutWriting) {
    const AmodalReasoner reasoner = tiny_reasoner(30.f);
    const fg::FrustumObservation good = forward_observation();
    ConditionedDepth out[2] = {{-1, -1}, {-1, -1}};
    EXPECT_EQ(reasoner.condition(nullptr, 1, out), Status::InvalidArgument);
    EXPECT_EQ(reasoner.condition(&good, 1, nullptr), Status::InvalidArgument);
    EXPECT_EQ(reasoner.condition(nullptr, 0, nullptr), Status::Ok);

    const auto rejects = [&](auto mutate, const double* origins = nullptr) {
        fg::FrustumObservation batch[2] = {good, good};
        mutate(batch[1]);
        EXPECT_EQ(reasoner.condition(batch, 2, out, nullptr, origins), Status::NonFiniteInput);
        EXPECT_EQ(out[0].depth, -1.0);  // nothing written, not even the valid row
    };
    rejects([](fg::FrustumObservation& o) { o.ray[1] = kNaNf; });
    rejects([](fg::FrustumObservation& o) { o.ray[2] = 0.f; });                     // zero-length ray
    rejects([](fg::FrustumObservation& o) { o.Sigma[4] = std::numeric_limits<float>::infinity(); });
    rejects([](fg::FrustumObservation& o) { o.depth_est = kNaNf; });
    rejects([](fg::FrustumObservation& o) { o.depth_hi = kNaNf; });
    const double bad_origin[] = {0, 0, 0, 0, std::numeric_limits<double>::quiet_NaN(), 0};
    rejects([](fg::FrustumObservation&) {}, bad_origin);
}

TEST(AmodalReasoner, AcceptsAnInfiniteDepthBound) {
    const AmodalReasoner reasoner = tiny_reasoner(30.f);
    fg::FrustumObservation o = forward_observation();
    o.depth_hi = std::numeric_limits<float>::infinity();
    ConditionedDepth out{};
    EXPECT_EQ(reasoner.condition(&o, 1, &out), Status::Ok);
}

TEST(AmodalReasoner, RejectsAnInvalidWorldUp) {
    const auto geometry = test::geometry(test::plane_z(1.f));
    EXPECT_THROW(AmodalReasoner(geometry, test::tiny_camera(), {0, 0, 0}), std::invalid_argument);
    EXPECT_THROW(AmodalReasoner(geometry, test::tiny_camera(), {0, std::numeric_limits<double>::quiet_NaN(), 1}),
                 std::invalid_argument);
}

class SceneReasoner : public ::testing::Test {
protected:
    // Floor plus a low box in front of the objects (the corpus occluder_box scene).
    SceneReasoner()
        : camera_(test::look_at({-6, 0, 4}, {2, 0, 0.5}, 96, 72, 80)),
          reasoner_(test::geometry(scene()), camera_, test::kUp) {
        for (const double y : {-1.5, 0.0, 1.5}) {
            for (const double x : {2.5, 3.5, 4.5}) {
                observations_.push_back(test::observation({-6, 0, 4}, {x, y, 0.9}));
            }
        }
    }
    static test::Mesh scene() {
        test::Mesh mesh = test::plane_z(0.f, 20.f);
        // box [0.5, 1.5] x [-2.5, 2.5] x [0, 1.2]: its camera-facing side and top
        test::append(mesh, {{0.5f, -2.5f, 0, 0.5f, 2.5f, 0, 0.5f, 2.5f, 1.2f, 0.5f, -2.5f, 1.2f}, {0, 2, 1, 0, 3, 2}});
        test::append(mesh, {{0.5f, -2.5f, 1.2f, 0.5f, 2.5f, 1.2f, 1.5f, 2.5f, 1.2f, 1.5f, -2.5f, 1.2f}, {0, 2, 1, 0, 3, 2}});
        return mesh;
    }
    std::vector<ConditionedDepth> run(const double* origins, std::vector<DecisionTrace>* traces) const {
        std::vector<ConditionedDepth> out(observations_.size());
        if (traces != nullptr) {
            traces->resize(observations_.size());
        }
        EXPECT_EQ(reasoner_.condition(observations_.data(), observations_.size(), out.data(),
                                      traces != nullptr ? traces->data() : nullptr, origins),
                  Status::Ok);
        return out;
    }
    CameraModel camera_;
    AmodalReasoner reasoner_;
    std::vector<fg::FrustumObservation> observations_;
};

TEST_F(SceneReasoner, BoxInFrontOccludesTheObjects) {
    std::vector<DecisionTrace> traces;
    const auto out = run(nullptr, &traces);
    size_t occluded = 0;
    for (size_t i = 0; i < out.size(); ++i) {
        if ((traces[i].flags & (OCCLUDED | UPDATED)) == (OCCLUDED | UPDATED)) {
            ++occluded;
            EXPECT_GT(out[i].variance, 0.0);
            EXPECT_TRUE(std::isfinite(out[i].depth));
        }
    }
    EXPECT_GT(occluded, 0u);
}

TEST_F(SceneReasoner, DefaultOriginIsTheCameraOrigin) {
    const std::vector<double> origins = [&] {
        std::vector<double> o;
        for (size_t i = 0; i < observations_.size(); ++i) {
            o.insert(o.end(), {camera_.pose[3], camera_.pose[7], camera_.pose[11]});
        }
        return o;
    }();
    std::vector<DecisionTrace> implicit_trace;
    std::vector<DecisionTrace> explicit_trace;
    const auto implicit_out = run(nullptr, &implicit_trace);
    const auto explicit_out = run(origins.data(), &explicit_trace);
    for (size_t i = 0; i < implicit_out.size(); ++i) {
        EXPECT_TRUE(test::identical(implicit_out[i], explicit_out[i])) << i;
        EXPECT_TRUE(test::identical(implicit_trace[i], explicit_trace[i])) << i;
    }
}

TEST_F(SceneReasoner, TheTraceDoesNotChangeTheResult) {
    std::vector<DecisionTrace> traces;
    const auto with_trace = run(nullptr, &traces);
    const auto without_trace = run(nullptr, nullptr);
    for (size_t i = 0; i < with_trace.size(); ++i) {
        EXPECT_TRUE(test::identical(with_trace[i], without_trace[i])) << i;
    }
}

TEST_F(SceneReasoner, IsMovable) {
    AmodalReasoner moved(std::move(reasoner_));
    EXPECT_EQ(moved.world_up(), test::kUp);
    EXPECT_EQ(moved.depth_map().width(), 96u);
}

}  // namespace
}  // namespace oc
