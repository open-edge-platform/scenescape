// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

// Threading model (design §5.8): results do not depend on the thread count, the TBB path or the
// number of concurrent callers.

#include <gtest/gtest.h>

#include <cstdint>
#include <cstring>
#include <memory>
#include <thread>
#include <vector>

#include "observation_conditioning/amodal_reasoner.hpp"
#include "support/fixtures.hpp"

namespace oc {
namespace {

struct Batch {
    std::vector<ConditionedDepth> out;
    std::vector<DecisionTrace> trace;
};

class Concurrency : public ::testing::Test {
protected:
    Concurrency()
        : scenario_(test::load_scenario(test::baseline(), "random_fuzz")),
          geometry_(SceneGeometry::create(scenario_.mesh)) {}

    AmodalReasoner reasoner(const ExecutionOptions& execution) const {
        return {geometry_, scenario_.camera, test::kUp, {}, execution};
    }
    Batch run(const AmodalReasoner& r) const {
        const size_t n = scenario_.observations.size();
        Batch b{std::vector<ConditionedDepth>(n), std::vector<DecisionTrace>(n)};
        EXPECT_EQ(r.condition(scenario_.observations.data(), n, b.out.data(), b.trace.data(), scenario_.origins.data()),
                  Status::Ok);
        return b;
    }
    static void expect_identical(const Batch& a, const Batch& b) {
        ASSERT_EQ(a.out.size(), b.out.size());
        for (size_t i = 0; i < a.out.size(); ++i) {
            ASSERT_TRUE(test::identical(a.out[i], b.out[i])) << i;
            ASSERT_TRUE(test::identical(a.trace[i], b.trace[i])) << i;
        }
    }

    test::Scenario scenario_;
    std::shared_ptr<const SceneGeometry> geometry_;
};

TEST_F(Concurrency, ParallelPathIsBitIdenticalToSerial) {
    ASSERT_GE(scenario_.observations.size(), 256u);
    const Batch serial = run(reasoner({.parallel_threshold = SIZE_MAX}));
    expect_identical(serial, run(reasoner({.parallel_threshold = 1})));
    expect_identical(serial, run(reasoner({.max_threads = 1, .parallel_threshold = 1})));
    expect_identical(serial, run(reasoner({.max_threads = 3, .parallel_threshold = 1})));
}

TEST_F(Concurrency, ConcurrentCallersShareOneReasoner) {
    const AmodalReasoner shared = reasoner({.parallel_threshold = 64});
    const Batch reference = run(shared);
    std::vector<Batch> results(8);
    std::vector<std::thread> threads;
    for (auto& result : results) {
        threads.emplace_back([&] {
            for (int repeat = 0; repeat < 20; ++repeat) {
                result = run(shared);
            }
        });
    }
    for (auto& thread : threads) {
        thread.join();
    }
    for (const auto& result : results) {
        expect_identical(reference, result);
    }
}

TEST_F(Concurrency, ConcurrentBakesShareOneGeometry) {
    const DepthMap reference(geometry_, scenario_.camera);
    std::vector<std::unique_ptr<DepthMap>> maps(6);
    std::vector<std::thread> threads;
    for (auto& map : maps) {
        threads.emplace_back([&] { map = std::make_unique<DepthMap>(geometry_, scenario_.camera); });
    }
    for (auto& thread : threads) {
        thread.join();
    }
    for (const auto& map : maps) {
        ASSERT_EQ(0, std::memcmp(reference.t_hit_map().data(), map->t_hit_map().data(),
                                 reference.t_hit_map().size_bytes()));
    }
}

}  // namespace
}  // namespace oc
