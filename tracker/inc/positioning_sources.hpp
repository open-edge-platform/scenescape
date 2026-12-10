// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include "positioning_assignments.hpp"
#include "scene_loader.hpp"

#include <optional>
#include <string>
#include <string_view>
#include <vector>

namespace tracker::positioning {

/**
 * @brief PoseContext frame of a scene (`scene:{scene_uid}`), as published by Positioning.
 * @param scene_uid Manager scene UID
 */
[[nodiscard]] std::string frameIdForScene(std::string_view scene_uid);

/// A camera whose pose comes from the Positioning service.
struct PositionedSource {
    std::string source_id;                  ///< Pose topic segment; the camera UID
    std::string scene_uid;                  ///< Scene of the camera
    std::optional<std::string> resolver_id; ///< Empty: not in the manifest, fail closed
    std::string expected_frame_id;          ///< PoseContext frame_id the pose must carry
    std::optional<std::string> expected_calibration_version; ///< Pinned when known
    Camera camera; ///< Static intrinsics and extrinsics (the home pose)
};

/**
 * @brief The cameras of the loaded scenes whose pose comes from the Positioning service.
 *
 * The only place that decides which cameras are positioned: today every camera with a
 * Manager `ptz_calibration`. Cameras without an entry in @p assignments are returned with an
 * empty resolver_id so the consumer can fail closed.
 *
 * @param scenes Loaded scenes
 * @param assignments source_id -> resolver_id manifest
 * @return One entry per positioned camera, in scene and camera order
 */
[[nodiscard]] std::vector<PositionedSource> positionedSources(const std::vector<Scene>& scenes,
                                                              const Assignments& assignments);

} // namespace tracker::positioning
