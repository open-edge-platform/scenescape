// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include "scene_loader.hpp"
#include "tracking_types.hpp"

namespace tracker {

/**
 * @brief Move a child-scene track into the parent scene frame.
 *
 * The pose is a camera-style extrinsic (Euler XYZ degrees, translation, scale). Translation is
 * mapped with the full pose; velocity with its linear part (rotation and scale). The orientation
 * is composed with the pure pose rotation, so non-uniform scale does not skew it. Size, angular
 * velocity, uncertainty and all other fields are copied unchanged.
 */
Track transform_track(const Track& track, const CameraExtrinsics& pose);

} // namespace tracker
