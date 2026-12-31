// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

// constants.hpp and the DecisionFlags mirror the Python sources one to one (single source of
// tuning values, design §5.4).

#include <gtest/gtest.h>

#include <fstream>
#include <map>
#include <regex>
#include <sstream>
#include <string>

#include "observation_conditioning/constants.hpp"
#include "observation_conditioning/types.hpp"
#include "support/fixtures.hpp"

namespace oc {
namespace {

std::string read(const std::filesystem::path& path) {
    std::ifstream file(path);
    std::stringstream text;
    text << file.rdbuf();
    return text.str();
}

TEST(Constants, MirrorConstantsPy) {
    namespace c = constants;
    const std::map<std::string, double> cpp = {
        {"DEFAULT_NUM_LAYERS", c::DEFAULT_NUM_LAYERS},
        {"PEEL_EPS", c::PEEL_EPS},
        {"DEGENERATE_CROSS_TOL", c::DEGENERATE_CROSS_TOL},
        {"PROBE_DEVS_AT_PREMISE", c::PROBE_DEVS_AT_PREMISE},
        {"PROBE_DEVS_OVER_PREMISE", c::PROBE_DEVS_OVER_PREMISE},
        {"OCC_SIGMA_FRAC", c::OCC_SIGMA_FRAC},
        {"VERT_BAND_LOW_DEG", c::VERT_BAND_LOW_DEG},
        {"VERT_BAND_HIGH_DEG", c::VERT_BAND_HIGH_DEG},
        {"SPECTRUM_SAMPLES", static_cast<double>(c::SPECTRUM_SAMPLES)},
        {"SPECTRUM_MIN_RISE_M", c::SPECTRUM_MIN_RISE_M},
        {"TOTAL_OCC_SAMPLES", static_cast<double>(c::TOTAL_OCC_SAMPLES)},
        {"TOTAL_OCC_FRACTION", c::TOTAL_OCC_FRACTION},
        {"TOTAL_OCC_BLOCK_MARGIN_M", c::TOTAL_OCC_BLOCK_MARGIN_M},
        {"ADAPTIVE_DAMPING_K", c::ADAPTIVE_DAMPING_K},
        {"OCC_RESIDUAL_R", c::OCC_RESIDUAL_R},
        {"WALL_OCCLUDER_MARGIN_M", c::WALL_OCCLUDER_MARGIN_M},
    };
    std::map<std::string, double> python;
    const std::string source = read(test::python_dir() / "constants.py");
    const std::regex assignment(R"(^([A-Z][A-Z0-9_]*)\s*=\s*([-+0-9.eE]+))", std::regex::multiline);
    for (auto it = std::sregex_iterator(source.begin(), source.end(), assignment); it != std::sregex_iterator(); ++it) {
        python[(*it)[1]] = std::stod((*it)[2]);
    }
    EXPECT_EQ(python, cpp);
}

TEST(Constants, DecisionFlagsMirrorThePythonReference) {
    const std::map<std::string, int> cpp = {
        {"FREE_3D", FREE_3D},           {"OCCLUDED", OCCLUDED},         {"WALL_VERTICAL", WALL_VERTICAL},
        {"WALL_SPECTRUM", WALL_SPECTRUM}, {"TOTAL_OCCLUSION", TOTAL_OCCLUSION}, {"WALL_DROPPED", WALL_DROPPED},
        {"EMPTY_INTERVAL", EMPTY_INTERVAL}, {"UPDATED", UPDATED},
    };
    std::map<std::string, int> python;
    const std::string source = read(test::python_dir() / "amodal_reasoner.py");
    const std::regex bit(R"rx("([A-Z_0-9]+)":\s*1\s*<<\s*(\d+))rx");
    for (auto it = std::sregex_iterator(source.begin(), source.end(), bit); it != std::sregex_iterator(); ++it) {
        python[(*it)[1]] = 1 << std::stoi((*it)[2]);
    }
    EXPECT_EQ(python, cpp);
}

}  // namespace
}  // namespace oc
