// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include "pose_view.hpp"

#include <cstdint>
#include <memory>
#include <optional>
#include <string>
#include <string_view>

namespace tracker::ptz {

/// Canonical invalid_reason (shared with the Controller and external sources).
enum class InvalidReason : uint8_t {
    None,
    NoPoseAvailable,
    PoseExpired,
    InvalidPose
};

/// PTZ reason_detail (Resolver-published) and consumer-only dwell admission details.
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
 * @brief Fields of a validated PoseContext used for dwell admission and projection.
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

/// Dwell limits in integer nanoseconds (see secondsToNs).
struct DwellConfig {
    int64_t max_pose_age_ns = 0;
    int64_t max_detection_pipeline_latency_ns = 0;
    int64_t max_detection_timestamp_uncertainty_ns = 0;
};

/// Result of DwellTracker::evaluate().
struct AdmissionDecision {
    bool admitted = false;
    InvalidReason invalid_reason = InvalidReason::None;
    ReasonDetail reason_detail = ReasonDetail::None;
    PoseSnapshotPtr pose;
    std::optional<double> dwell_elapsed_s;
};

/**
 * @brief Per-source dwell state for one PTZ camera (port of positioning_dwell.DwellTracker).
 *
 * The check order, reset rules, and integer-ns comparisons are normative and identical
 * to the Python Controller implementation; both are verified against
 * tests/data/ptz/dwell_conformance.json. Not thread-safe; evaluate() does not allocate.
 */
class DwellTracker {
public:
    /**
     * @param source_id PTZ camera (pose source) this tracker belongs to
     * @param resolver_id Resolver whose status resets dwell
     * @param config Dwell limits
     * @param expected_frame_id PoseContext frame_id to require (scene frame), if any
     * @param expected_calibration_version Calibration the pose must match, if any
     */
    DwellTracker(std::string source_id, std::string resolver_id, DwellConfig config,
                 std::optional<std::string> expected_frame_id = std::nullopt,
                 std::optional<std::string> expected_calibration_version = std::nullopt);

    /// @brief Restart the dwell window; the latest pose is kept.
    void reset();

    /// @brief Change the required calibration version; resets dwell when it differs.
    void setExpectedCalibrationVersion(const std::optional<std::string>& calibration_version);

    /**
     * @brief Apply a Resolver status/LWT; any session change or non-online status resets dwell.
     * @param resolver_id Resolver that published the status (ignored when it is not ours)
     * @param online Whether the Resolver reports itself online
     * @param session_ns Session start time published with the status
     */
    void onStatus(std::string_view resolver_id, bool online, int64_t session_ns);

    /// @brief Apply a validated PoseContext, updating the stationary window.
    void onPose(PoseSnapshotPtr pose);

    /**
     * @brief Decide whether a detection may be projected with the latest pose.
     * @param observation_timestamp_ns Acquisition time of the detection message
     * @param local_now_ns Synchronized local time
     */
    [[nodiscard]] AdmissionDecision evaluate(int64_t observation_timestamp_ns,
                                             int64_t local_now_ns) const;

    [[nodiscard]] const PoseSnapshotPtr& latestPose() const { return latest_; }
    [[nodiscard]] std::optional<int64_t> stationarySinceNs() const { return stationary_since_ns_; }
    [[nodiscard]] const std::string& sourceId() const { return source_id_; }
    [[nodiscard]] const std::string& resolverId() const { return resolver_id_; }
    [[nodiscard]] const std::optional<std::string>& expectedFrameId() const {
        return expected_frame_id_;
    }
    [[nodiscard]] const std::optional<std::string>& expectedCalibrationVersion() const {
        return expected_calibration_version_;
    }

private:
    [[nodiscard]] bool usableForDwell(const PoseSnapshot& pose) const;
    [[nodiscard]] std::optional<AdmissionDecision> poseRejection() const;

    std::string source_id_;
    std::string resolver_id_;
    DwellConfig config_;
    std::optional<std::string> expected_frame_id_;
    std::optional<std::string> expected_calibration_version_;
    PoseSnapshotPtr latest_;
    std::optional<int64_t> session_ns_;
    std::optional<int64_t> stationary_since_ns_;
    int64_t stationary_since_uncertainty_ns_ = 0;
    PoseSnapshotPtr latest_stationary_;
};

} // namespace tracker::ptz
