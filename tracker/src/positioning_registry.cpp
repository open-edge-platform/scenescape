// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include "positioning_registry.hpp"

#include "logger.hpp"
#include "metrics.hpp"
#include "positioning_time.hpp"

#include <algorithm>
#include <set>

namespace tracker::positioning {

namespace {

PoseAdmission rejection(ReasonDetail detail, bool managed = true) {
    PoseAdmission admission;
    admission.managed = managed;
    admission.invalid_reason = canonicalReason(detail);
    admission.reason_detail = detail;
    return admission;
}

void fillPoseFields(PoseAdmission& admission, int64_t now_ns) {
    if (!admission.pose) {
        return;
    }
    const auto age_ns = std::max<int64_t>(0, now_ns - admission.pose->timestamp_ns);
    admission.pose_age_s = static_cast<double>(age_ns) / static_cast<double>(kNsPerS);
    admission.timestamp_uncertainty_s =
        static_cast<double>(admission.pose->timestamp_uncertainty_ns) /
        static_cast<double>(kNsPerS);
}

} // namespace

std::string_view topicSegment(std::string_view topic, std::string_view prefix) {
    if (!topic.starts_with(prefix)) {
        return {};
    }
    auto segment = topic.substr(prefix.size());
    if (segment.find('/') != std::string_view::npos) {
        return {};
    }
    return segment;
}

PoseRegistry::PoseRegistry(const std::vector<PositionedSource>& sources,
                           const AdmissionPolicyFactory& make_policy, PoseMessageParser parser,
                           PoseClock clock)
    : parser_(std::move(parser)), clock_(std::move(clock)) {
    for (const auto& source : sources) {
        if (!source.resolver_id) {
            sources_.emplace(source.source_id, nullptr);
            continue;
        }
        sources_.emplace(source.source_id, std::make_unique<SourceState>(SourceState{
                                               make_policy(source), *source.resolver_id}));
    }
}

std::optional<PoseRejectStage> PoseRegistry::onPoseMessage(std::string_view topic,
                                                           std::string_view payload) {
    auto stage = applyPose(topic, payload);
    if (stage) {
        Metrics::inc_ptz_pose_rejected({{kAttrStage, toString(*stage)}});
    }
    return stage;
}

std::optional<PoseRejectStage> PoseRegistry::applyPose(std::string_view topic,
                                                       std::string_view payload) {
    auto parsed = parser_.parsePose(payload);
    if (parsed.stage) {
        return parsed.stage;
    }
    auto source_id = topicSegment(topic, kPoseTopicPrefix);
    if (source_id.empty()) {
        return PoseRejectStage::Topic;
    }
    // Routed by topic; a payload naming another source resets that source's dwell.
    std::lock_guard lock(mutex_);
    auto it = sources_.find(std::string(source_id));
    if (it == sources_.end() || !it->second) {
        return PoseRejectStage::Unmanaged;
    }
    it->second->policy->onPose(std::move(parsed.pose));
    return std::nullopt;
}

std::optional<PoseRejectStage> PoseRegistry::onStatusMessage(std::string_view topic,
                                                             std::string_view payload) {
    auto stage = applyStatus(topic, payload);
    if (stage) {
        Metrics::inc_ptz_pose_rejected({{kAttrStage, toString(*stage)}});
    }
    return stage;
}

std::optional<PoseRejectStage> PoseRegistry::applyStatus(std::string_view topic,
                                                         std::string_view payload) {
    auto parsed = parser_.parseStatus(payload);
    if (parsed.stage) {
        return parsed.stage;
    }
    const auto& status = *parsed.status;
    if (topicSegment(topic, kStatusTopicPrefix) != status.resolver_id) {
        return PoseRejectStage::Topic;
    }
    std::lock_guard lock(mutex_);
    for (auto& [camera_id, state] : sources_) {
        if (state) {
            state->policy->onStatus(status.resolver_id, status.online, status.session_ns);
        }
    }
    return std::nullopt;
}

PoseAdmission PoseRegistry::admit(const std::string& camera_id, int64_t observation_ns) {
    return admitAt(camera_id, observation_ns, clock_());
}

PoseAdmission PoseRegistry::admitAt(const std::string& camera_id, int64_t observation_ns,
                                    PoseClockReading clock) {
    std::lock_guard lock(mutex_);
    auto it = sources_.find(camera_id);
    if (it == sources_.end() || !it->second) {
        reportUnassigned(camera_id);
        return rejection(ReasonDetail::NoSample, false);
    }
    auto decision = it->second->policy->evaluate(observation_ns, clock.now_ns);

    PoseAdmission admission;
    admission.dwell_elapsed_s = decision.dwell_elapsed_s;
    admission.pose = std::move(decision.pose);
    if (decision.admitted && !clock.synchronized) {
        admission.invalid_reason = canonicalReason(ReasonDetail::SampleStale);
        admission.reason_detail = ReasonDetail::SampleStale;
    } else if (decision.admitted) {
        admission.admitted = true;
        admission.stationary_since_ns = decision.stationary_since_ns;
    } else {
        admission.invalid_reason = decision.invalid_reason;
        admission.reason_detail = decision.reason_detail;
    }
    fillPoseFields(admission, clock.now_ns);
    return admission;
}

void PoseRegistry::reportUnassigned(const std::string& camera_id) {
    if (!reported_unassigned_.insert(camera_id).second) {
        return;
    }
    LOG_ERROR("PTZ camera {} has no resolver in the positioning assignment manifest; its "
              "detections are dropped",
              camera_id);
}

std::vector<std::string> PoseRegistry::poseSourceIds() const {
    std::vector<std::string> ids;
    for (const auto& [camera_id, state] : sources_) {
        if (state) {
            ids.push_back(camera_id);
        }
    }
    std::sort(ids.begin(), ids.end());
    return ids;
}

std::vector<std::string> PoseRegistry::resolverIds() const {
    std::set<std::string> ids;
    for (const auto& [camera_id, state] : sources_) {
        if (state) {
            ids.insert(state->resolver_id);
        }
    }
    return {ids.begin(), ids.end()};
}

} // namespace tracker::positioning
