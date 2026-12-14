// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include "positioning_pose.hpp"

#include <array>
#include <cstddef>

namespace tracker::positioning {

namespace {

struct ReasonRow {
    ReasonDetail detail = ReasonDetail::None;
    const char* name = nullptr; ///< Wire name; empty for None
    InvalidReason canonical = InvalidReason::None;
};

/// Details a Resolver publishes in a PoseContext (PTZ Resolver today).
constexpr std::array kPublisherReasons = std::to_array<ReasonRow>({
    {ReasonDetail::NoSample, "no_sample", InvalidReason::NoPoseAvailable},
    {ReasonDetail::SampleStale, "sample_stale", InvalidReason::PoseExpired},
    {ReasonDetail::Moving, "moving", InvalidReason::InvalidPose},
    {ReasonDetail::Settling, "settling", InvalidReason::InvalidPose},
    {ReasonDetail::CalibrationMissing, "calibration_missing", InvalidReason::InvalidPose},
    {ReasonDetail::CalibrationChanged, "calibration_changed", InvalidReason::InvalidPose},
    {ReasonDetail::InvalidSample, "invalid_sample", InvalidReason::InvalidPose},
    {ReasonDetail::BacklashUnknown, "backlash_unknown", InvalidReason::InvalidPose},
});

/// Details only the consumer's admission produces; never published.
constexpr std::array kConsumerReasons = std::to_array<ReasonRow>({
    {ReasonDetail::DwellIncomplete, "dwell_incomplete", InvalidReason::InvalidPose},
    {ReasonDetail::ObservationBeforeDwell, "observation_before_dwell", InvalidReason::InvalidPose},
    {ReasonDetail::DetectionTooOld, "detection_too_old", InvalidReason::PoseExpired},
    {ReasonDetail::FrameMismatch, "frame_mismatch", InvalidReason::InvalidPose},
});

/// Rows indexed by ReasonDetail. A detail without a row, or with two, fails to compile.
constexpr std::array<ReasonRow, kReasonDetailCount> buildReasonTable() {
    std::array<ReasonRow, kReasonDetailCount> table{};
    std::array<bool, kReasonDetailCount> placed{};
    table[0] = {ReasonDetail::None, "", InvalidReason::None};
    placed[0] = true;
    const auto place = [&](const ReasonRow& row) {
        const auto index = static_cast<size_t>(row.detail);
        if (index >= kReasonDetailCount || placed[index]) {
            throw "ReasonDetail has two rows or kReasonDetailCount is too small";
        }
        table[index] = row;
        placed[index] = true;
    };
    for (const auto& row : kPublisherReasons) {
        place(row);
    }
    for (const auto& row : kConsumerReasons) {
        place(row);
    }
    for (const bool done : placed) {
        if (!done) {
            throw "ReasonDetail without a row in the reasons table";
        }
    }
    return table;
}

constexpr auto kReasonTable = buildReasonTable();

} // namespace

const char* toString(InvalidReason reason) {
    switch (reason) {
        case InvalidReason::NoPoseAvailable:
            return "no_pose_available";
        case InvalidReason::PoseExpired:
            return "pose_expired";
        case InvalidReason::InvalidPose:
            return "invalid_pose";
        default:
            return "";
    }
}

const char* toString(ReasonDetail detail) {
    return kReasonTable[static_cast<size_t>(detail)].name;
}

std::optional<InvalidReason> parseInvalidReason(std::string_view text) {
    for (auto reason :
         {InvalidReason::NoPoseAvailable, InvalidReason::PoseExpired, InvalidReason::InvalidPose}) {
        if (text == toString(reason)) {
            return reason;
        }
    }
    return std::nullopt;
}

std::optional<ReasonDetail> parseReasonDetail(std::string_view text) {
    for (size_t i = 1; i < kReasonTable.size(); ++i) {
        if (text == kReasonTable[i].name) {
            return static_cast<ReasonDetail>(i);
        }
    }
    return std::nullopt;
}

std::optional<MotionState> parseMotionState(std::string_view text) {
    if (text == "stationary") {
        return MotionState::Stationary;
    }
    if (text == "slewing") {
        return MotionState::Slewing;
    }
    if (text == "settling") {
        return MotionState::Settling;
    }
    if (text == "unknown") {
        return MotionState::Unknown;
    }
    return std::nullopt;
}

InvalidReason canonicalReason(ReasonDetail detail) {
    return kReasonTable[static_cast<size_t>(detail)].canonical;
}

} // namespace tracker::positioning
