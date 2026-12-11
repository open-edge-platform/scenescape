// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include <chrono>
#include <cstdint>
#include <optional>
#include <string_view>

namespace tracker::positioning {

inline constexpr int64_t kNsPerS = 1'000'000'000;

/**
 * @brief Parse an ISO-8601 timestamp with an explicit timezone into integer ns since the epoch.
 *
 * Accepts `YYYY-MM-DD[T| ]HH:MM:SS[.fraction](Z|z|+HH:MM|-HH:MM)`. The fraction is truncated
 * to microseconds, matching `scene_common.positioning_dwell.parse_timestamp_ns`, so boundary
 * comparisons are identical in the Controller and the Tracker.
 *
 * time_utils::parseTimestamp is not reusable here: it requires `T` and `Z` and keeps only
 * milliseconds, while the dwell contract compares integer ns and accepts the Controller's formats.
 *
 * @return Nanoseconds since the Unix epoch, or nullopt when the text is not a valid timestamp
 */
[[nodiscard]] std::optional<int64_t> parseIsoTimestampNs(std::string_view text);

/**
 * @brief Seconds to integer ns, rounding half to even like Python's `int(round(x * 1e9))`.
 * @param seconds Duration in seconds
 */
[[nodiscard]] int64_t secondsToNs(double seconds);

/// @brief Integer ns since the Unix epoch of @p time_point (truncated).
[[nodiscard]] inline int64_t toNs(std::chrono::system_clock::time_point time_point) {
    return std::chrono::duration_cast<std::chrono::nanoseconds>(time_point.time_since_epoch())
        .count();
}

} // namespace tracker::positioning
