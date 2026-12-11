// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include "pose_view.hpp"

#include <cstdint>
#include <memory>
#include <optional>
#include <string>
#include <string_view>

namespace tracker::positioning {

/// Canonical invalid_reason (shared with the Controller and external sources).
enum class InvalidReason : uint8_t {
    None,
    NoPoseAvailable,
    PoseExpired,
    InvalidPose
};

/// PTZ reason_detail (Resolver-published) and consumer-only admission details. A new value
/// needs a row in the reasons table in positioning_pose.cpp and a larger kReasonDetailCount.
enum class ReasonDetail : uint8_t {
    None,
    NoSample,
    SampleStale,
    Moving,
    Settling,
    CalibrationMissing,
    CalibrationChanged,
    InvalidSample,
    BacklashUnknown,
    DwellIncomplete,
    ObservationBeforeDwell,
    DetectionTooOld,
    FrameMismatch,
};
inline constexpr size_t kReasonDetailCount = 13;

/// Motion state published with a PoseContext; only Stationary poses count toward dwell.
enum class MotionState : uint8_t {
    Stationary,
    Slewing,
    Settling,
    Unknown
};

/**
 * @brief Wire name of an enum value (the label used in metrics, logs, and payloads).
 * @return Static string, never null
 */
[[nodiscard]] const char* toString(InvalidReason reason);
/// @copydoc toString(InvalidReason)
[[nodiscard]] const char* toString(ReasonDetail detail);

/**
 * @brief Parse a wire name into an enum value.
 * @param text Name as published by the Resolver
 * @return The value, or nullopt for an unknown name
 */
[[nodiscard]] std::optional<InvalidReason> parseInvalidReason(std::string_view text);
/// @copydoc parseInvalidReason
[[nodiscard]] std::optional<ReasonDetail> parseReasonDetail(std::string_view text);
/// @copydoc parseInvalidReason
[[nodiscard]] std::optional<MotionState> parseMotionState(std::string_view text);

/**
 * @brief Canonical invalid_reason of a reason_detail (positioning_reasons.canonical_reason).
 * @param detail Reason detail of a pose or an admission decision
 */
[[nodiscard]] InvalidReason canonicalReason(ReasonDetail detail);

/**
 * @brief Fields of a validated PoseContext used for admission and projection.
 *
 * Immutable once built; shared by every batch the pose admits.
 */
struct PoseSnapshot {
    std::string source_id;
    int64_t sequence = 0;
    int64_t timestamp_ns = 0;
    int64_t valid_until_ns = 0;
    int64_t timestamp_uncertainty_ns = 0;
    bool valid = false;
    MotionState motion_state = MotionState::Unknown;
    std::string calibration_version;
    std::optional<std::string> frame_id;
    InvalidReason invalid_reason = InvalidReason::None;
    ReasonDetail reason_detail = ReasonDetail::None;
    std::optional<PoseView> view; ///< Present when valid (rigid scene_from_camera)
};

using PoseSnapshotPtr = std::shared_ptr<const PoseSnapshot>;

} // namespace tracker::positioning
