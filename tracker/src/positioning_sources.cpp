// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include "positioning_sources.hpp"

namespace tracker::positioning {

std::string frameIdForScene(std::string_view scene_uid) {
    return "scene:" + std::string(scene_uid);
}

std::vector<PositionedSource> positionedSources(const std::vector<Scene>& scenes,
                                                const Assignments& assignments) {
    std::vector<PositionedSource> sources;
    for (const auto& scene : scenes) {
        for (const auto& camera : scene.cameras) {
            if (!camera.ptz.has_value()) {
                continue;
            }
            PositionedSource source;
            source.source_id = camera.uid;
            source.scene_uid = scene.uid;
            if (auto resolver = assignments.find(camera.uid); resolver != assignments.end()) {
                source.resolver_id = resolver->second;
            }
            source.expected_frame_id = frameIdForScene(scene.uid);
            source.expected_calibration_version = camera.ptz->calibration_version;
            source.camera = camera;
            sources.push_back(std::move(source));
        }
    }
    return sources;
}

} // namespace tracker::positioning
