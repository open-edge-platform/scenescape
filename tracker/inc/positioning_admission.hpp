// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include "positioning_pose.hpp"
#include "positioning_sources.hpp"

#include <cstdint>
#include <functional>
#include <memory>
#include <optional>
#include <string_view>

namespace tracker::positioning {

/// Result of AdmissionPolicy::evaluate().
struct AdmissionDecision {
    bool admitted = false;
    InvalidReason invalid_reason = InvalidReason::None;
    ReasonDetail reason_detail = ReasonDetail::None;
    PoseSnapshotPtr pose;
    std::optional<double> dwell_elapsed_s;
    std::optional<int64_t> stationary_since_ns; ///< Start of the pose window an admission rests on
};

/**
 * @brief How one positioned source decides whether a detection may be projected with its pose.
 *
 * The extension point for pose source types: the registry owns one policy per source and
 * knows nothing of its internals. Not thread-safe (the registry serializes calls);
 * evaluate() runs once per detection message and must not allocate.
 */
class AdmissionPolicy {
public:
    virtual ~AdmissionPolicy() = default;

    /// @brief Apply a validated PoseContext routed to this source.
    virtual void onPose(PoseSnapshotPtr pose) = 0;

    /**
     * @brief Apply a Resolver status/LWT.
     * @param resolver_id Resolver that published the status; ignore it when it is not ours
     * @param online Whether the Resolver reports itself online
     * @param session_ns Session start time published with the status
     */
    virtual void onStatus(std::string_view resolver_id, bool online, int64_t session_ns) = 0;

    /**
     * @brief Decide whether a detection may be projected with the latest pose.
     * @param observation_ns Acquisition time of the detection message
     * @param now_ns Synchronized local time
     */
    [[nodiscard]] virtual AdmissionDecision evaluate(int64_t observation_ns,
                                                     int64_t now_ns) const = 0;
};

/// Creates the policy of a source that has a resolver; called once per such source at startup.
using AdmissionPolicyFactory =
    std::function<std::unique_ptr<AdmissionPolicy>(const PositionedSource&)>;

} // namespace tracker::positioning
