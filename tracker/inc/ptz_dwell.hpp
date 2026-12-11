// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include "config_loader.hpp"
#include "positioning_admission.hpp"

#include <cstdint>
#include <optional>
#include <string>
#include <string_view>

namespace tracker::ptz {

using positioning::AdmissionDecision;
using positioning::PoseSnapshot;
using positioning::PoseSnapshotPtr;

/// Dwell limits in integer nanoseconds (see secondsToNs).
struct DwellConfig {
    int64_t max_pose_age_ns = 0;
    int64_t max_detection_pipeline_latency_ns = 0;
    int64_t max_detection_timestamp_uncertainty_ns = 0;
};

/// @brief Dwell limits (integer ns) from the service PTZ configuration.
[[nodiscard]] DwellConfig dwellConfigFrom(const PtzConfig& config);

/**
 * @brief Per-source dwell state for one PTZ camera (port of positioning_dwell.DwellTracker).
 *
 * The check order, reset rules, and integer-ns comparisons are normative and identical
 * to the Python Controller implementation; both are verified against
 * tests/data/ptz/dwell_conformance.json. Not thread-safe; evaluate() does not allocate.
 */
class DwellTracker final : public positioning::AdmissionPolicy {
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
    void onStatus(std::string_view resolver_id, bool online, int64_t session_ns) override;

    /// @brief Apply a validated PoseContext, updating the stationary window.
    void onPose(PoseSnapshotPtr pose) override;

    /**
     * @brief Decide whether a detection may be projected with the latest pose.
     * @param observation_timestamp_ns Acquisition time of the detection message
     * @param local_now_ns Synchronized local time
     */
    [[nodiscard]] AdmissionDecision evaluate(int64_t observation_timestamp_ns,
                                             int64_t local_now_ns) const override;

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
