// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include <gtest/gtest.h>

#include <cmath>
#include <cstdio>
#include <limits>

#include "detail/truncnorm.hpp"
#include "support/fixtures.hpp"

namespace oc {
namespace {

using detail::log_gauss_mass;
using detail::truncnorm_mv;

constexpr double kInf = std::numeric_limits<double>::infinity();
constexpr double kNaN = std::numeric_limits<double>::quiet_NaN();

bool same_or_close(double actual, double expected, double rtol) {
    if (std::isnan(expected)) {
        return std::isnan(actual);
    }
    return actual == expected || std::abs(actual - expected) <= rtol * std::abs(expected);
}

// tests/data/truncnorm-grid.ocb: SciPy 1.17 truncnorm.stats over ±inf bounds, tails to |x| = 1e3,
// narrow intervals and three loc/scale pairs (tests/tools/generate_truncnorm_grid.py).
TEST(TruncNorm, ReproducesSciPyOnTheGrid) {
    const test::OcbFile grid(test::data_dir() / "truncnorm-grid.ocb");
    const auto a = grid.at("a").as<double>();
    const auto b = grid.at("b").as<double>();
    const auto loc = grid.at("loc").as<double>();
    const auto scale = grid.at("scale").as<double>();
    const auto mean = grid.at("mean").as<double>();
    const auto var = grid.at("var").as<double>();
    ASSERT_GT(a.size(), 3000u);
    size_t bit_equal = 0;
    double worst = 0;
    for (size_t i = 0; i < a.size(); ++i) {
        const auto moments = truncnorm_mv(a[i], b[i], loc[i], scale[i]);
        ASSERT_TRUE(same_or_close(moments.mean, mean[i], 1e-12)) << "a=" << a[i] << " b=" << b[i];
        ASSERT_TRUE(same_or_close(moments.var, var[i], 1e-12)) << "a=" << a[i] << " b=" << b[i];
        bit_equal += (moments.mean == mean[i] || std::isnan(mean[i])) && (moments.var == var[i] || std::isnan(var[i]));
        if (std::isfinite(var[i]) && var[i] != 0) {
            worst = std::max(worst, std::abs(moments.var - var[i]) / std::abs(var[i]));
        }
    }
    char summary[96];
    std::snprintf(summary, sizeof summary, "bit-equal %zu/%zu, max rel var %.1e", bit_equal, a.size(), worst);
    RecordProperty("scipy_parity", summary);
}

TEST(TruncNorm, UntruncatedIsTheNormalItself) {
    const auto m = truncnorm_mv(-kInf, kInf, 3.5, 0.25);
    EXPECT_EQ(m.mean, 3.5);
    EXPECT_EQ(m.var, 0.0625);
}

TEST(TruncNorm, InvalidArgumentsGiveNaN) {
    for (const auto& [a, b, loc, scale] : {std::array<double, 4>{1, 1, 0, 1}, {2, 1, 0, 1}, {0, 1, 0, 0},
                                           {0, 1, 0, -1}, {0, 1, kNaN, 1}, {kNaN, 1, 0, 1}}) {
        const auto m = truncnorm_mv(a, b, loc, scale);
        EXPECT_TRUE(std::isnan(m.mean) && std::isnan(m.var)) << a << " " << b << " " << loc << " " << scale;
    }
}

TEST(TruncNorm, LogGaussMassCoversAllThreeCases) {
    EXPECT_NEAR(log_gauss_mass(-kInf, 0.0), std::log(0.5), 1e-16);  // left
    EXPECT_NEAR(log_gauss_mass(0.0, kInf), std::log(0.5), 1e-16);   // central (b > 0, a = 0)
    EXPECT_NEAR(log_gauss_mass(1.0, kInf), std::log(0.15865525393145707), 1e-15);  // right
    // SciPy: _log_gauss_mass(-40, -39) = -765.0831565643776; the deep left tail stays finite.
    EXPECT_NEAR(log_gauss_mass(-40.0, -39.0), -765.0831565643776, 1e-12 * 765);
}

}  // namespace
}  // namespace oc
