// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include "positioning_admission.hpp"
#include "positioning_pose_parser.hpp"
#include "positioning_sources.hpp"

#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace tracker::positioning {

inline constexpr const char* kPoseTopicPrefix = "scenescape/positioning/pose/";
inline constexpr const char* kStatusTopicPrefix = "scenescape/positioning/status/";
inline constexpr const char* kPoseTopicPattern = "scenescape/positioning/pose/{}";
inline constexpr const char* kStatusTopicPattern = "scenescape/positioning/status/{}";

/// Synchronized local time as seen by the admission contract.
struct PoseClockReading {
    int64_t now_ns = 0;        ///< Synchronized local time
    bool synchronized = false; ///< NTP synced and offset within max_clock_offset_s
};

/// Source of the synchronized local time; injected so tests control it.
using PoseClock = std::function<PoseClockReading()>;

/**
 * @brief Topic segment after @p prefix.
 * @param topic Full MQTT topic
 * @param prefix Topic prefix including the trailing slash
 * @return The segment; empty when the topic does not match or has more levels
 */
[[nodiscard]] std::string_view topicSegment(std::string_view topic, std::string_view prefix);

/**
 * @brief Outcome of the admission contract for one detection message of a positioned camera.
 */
struct PoseAdmission {
    bool admitted = false;
    bool managed = true; ///< false when the camera has no resolver assignment
    InvalidReason invalid_reason = InvalidReason::None;
    ReasonDetail reason_detail = ReasonDetail::None;
    PoseSnapshotPtr pose; ///< Admitting pose, or the pose the rejection refers to
    std::optional<double> pose_age_s;
    std::optional<double> timestamp_uncertainty_s;
    std::optional<double> dwell_elapsed_s;
    std::optional<int64_t> stationary_since_ns;
};

/**
 * @brief Per-source pose state for the positioned cameras of the loaded scenes.
 *
 * Holds one AdmissionPolicy per source that the deployment assigns to a Resolver. Pose and
 * status payloads are untrusted: they are size-bounded, schema-validated, guarded, and
 * routed by the topic source_id before they touch a policy. The set of sources is fixed at
 * construction (a Manager change restarts the Tracker), so isPositioned() is lock-free.
 * Detections are admitted or rejected immediately.
 */
class PoseRegistry {
public:
    /**
     * @param sources Positioned cameras; those without a resolver are unmanaged
     * @param make_policy Creates the admission policy of each source that has a resolver
     * @param parser Validator for PoseContext and status payloads
     * @param clock Synchronized local time
     */
    PoseRegistry(const std::vector<PositionedSource>& sources,
                 const AdmissionPolicyFactory& make_policy, PoseMessageParser parser,
                 PoseClock clock);

    /// @brief Whether @p camera_id is a positioned camera. Lock-free.
    [[nodiscard]] bool isPositioned(const std::string& camera_id) const {
        return sources_.contains(camera_id);
    }

    /**
     * @brief Apply a PoseContext.
     * @param topic `scenescape/positioning/pose/{source_id}`
     * @param payload Raw payload (untrusted)
     * @return The rejection stage, or nullopt when applied
     */
    std::optional<PoseRejectStage> onPoseMessage(std::string_view topic, std::string_view payload);

    /**
     * @brief Apply a resolver status/LWT.
     * @param topic `scenescape/positioning/status/{resolver_id}`
     * @param payload Raw payload (untrusted)
     * @return The rejection stage, or nullopt when applied
     */
    std::optional<PoseRejectStage> onStatusMessage(std::string_view topic,
                                                   std::string_view payload);

    /**
     * @brief Admission decision for a detection of a positioned camera.
     * @param camera_id Positioned camera UID
     * @param observation_ns Acquisition time of the detection message
     */
    [[nodiscard]] PoseAdmission admit(const std::string& camera_id, int64_t observation_ns);

    /// @brief Same as admit() with an explicit clock reading.
    [[nodiscard]] PoseAdmission admitAt(const std::string& camera_id, int64_t observation_ns,
                                        PoseClockReading clock);

    /// Assigned sources (pose topics to subscribe), sorted.
    [[nodiscard]] std::vector<std::string> poseSourceIds() const;

    /// Resolvers of the assigned sources (status topics to subscribe), sorted.
    [[nodiscard]] std::vector<std::string> resolverIds() const;

private:
    struct SourceState {
        std::unique_ptr<AdmissionPolicy> policy;
        std::string resolver_id;
    };

    std::optional<PoseRejectStage> applyPose(std::string_view topic, std::string_view payload);
    std::optional<PoseRejectStage> applyStatus(std::string_view topic, std::string_view payload);
    void reportUnassigned(const std::string& camera_id);

    PoseMessageParser parser_;
    PoseClock clock_;
    /// camera_id -> state; nullptr for cameras without a resolver assignment
    std::unordered_map<std::string, std::unique_ptr<SourceState>> sources_;
    mutable std::mutex mutex_;
    std::unordered_set<std::string> reported_unassigned_;
};

} // namespace tracker::positioning
