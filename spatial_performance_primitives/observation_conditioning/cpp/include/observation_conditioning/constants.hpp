// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include <cstddef>
#include <cstdint>

/// Tuning values in effect; a 1:1 mirror of python/observation_conditioning/constants.py
/// (a test compares the two files). Values are those of the original MVP (implementation.md §3).
namespace oc::constants {

// Depth map
inline constexpr uint32_t DEFAULT_NUM_LAYERS = 1;  // depth-peeling layers (first hit only)
inline constexpr double PEEL_EPS = 1e-4;           // ray-advance nudge past each hit (m), used as float32

// Frames and probes (Steps 1-6)
inline constexpr double DEGENERATE_CROSS_TOL = 1e-6;    // |r x up| below this: use the X axis
inline constexpr double PROBE_DEVS_AT_PREMISE = 2.0;    // probe offset in sigmas
inline constexpr double PROBE_DEVS_OVER_PREMISE = 2.1;  // probe offset in sigmas, just beyond

// Occlusion (Step 8, naive check)
inline constexpr double OCC_SIGMA_FRAC = 0.1;  // occlusion threshold as a fraction of sigma_d

// Wall (Step 9)
inline constexpr double VERT_BAND_LOW_DEG = 75.0;    // signed band low (unsigned in the spectrum)
inline constexpr double VERT_BAND_HIGH_DEG = 115.0;  // signed band high
inline constexpr size_t SPECTRUM_SAMPLES = 8;        // centroid -> top spectrum ray count
inline constexpr double SPECTRUM_MIN_RISE_M = 0.1;   // rise that makes a rising support (m)

// Total occlusion (Step 9.5)
inline constexpr size_t TOTAL_OCC_SAMPLES = 9;           // targets along the lower -> top column
inline constexpr double TOTAL_OCC_FRACTION = 0.9;        // blocked fraction for total occlusion
inline constexpr double TOTAL_OCC_BLOCK_MARGIN_M = 0.1;  // blocker nearer by more than this (m)

// Update (Step 10)
inline constexpr double ADAPTIVE_DAMPING_K = 2.0;      // 1/k damping on unexplained innovation
inline constexpr double OCC_RESIDUAL_R = 0.0;          // r_occ added to the prior variance
inline constexpr double WALL_OCCLUDER_MARGIN_M = 0.1;  // wall within this of the occluder: its face

}  // namespace oc::constants
