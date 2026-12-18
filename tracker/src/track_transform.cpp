// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include "track_transform.hpp"

#include "coordinate_transformer.hpp"

#include <cmath>

namespace tracker {

namespace {

cv::Matx33d quaternionToMatrix(const std::array<double, 4>& q) {
    const double norm = std::hypot(std::hypot(q[0], q[1]), std::hypot(q[2], q[3]));
    if (!std::isfinite(norm) || norm <= 1e-12) {
        return cv::Matx33d::eye();
    }
    const double x = q[0] / norm;
    const double y = q[1] / norm;
    const double z = q[2] / norm;
    const double w = q[3] / norm;
    return cv::Matx33d(1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - z * w), 2.0 * (x * z + y * w),
                       2.0 * (x * y + z * w), 1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - x * w),
                       2.0 * (x * z - y * w), 2.0 * (y * z + x * w), 1.0 - 2.0 * (x * x + y * y));
}

std::array<double, 4> matrixToQuaternion(const cv::Matx33d& m) {
    const double trace = m(0, 0) + m(1, 1) + m(2, 2);
    if (trace > 0.0) {
        const double s = std::sqrt(trace + 1.0) * 2.0;
        return {(m(2, 1) - m(1, 2)) / s, (m(0, 2) - m(2, 0)) / s, (m(1, 0) - m(0, 1)) / s,
                0.25 * s};
    }
    if (m(0, 0) > m(1, 1) && m(0, 0) > m(2, 2)) {
        const double s = std::sqrt(1.0 + m(0, 0) - m(1, 1) - m(2, 2)) * 2.0;
        return {0.25 * s, (m(0, 1) + m(1, 0)) / s, (m(0, 2) + m(2, 0)) / s,
                (m(2, 1) - m(1, 2)) / s};
    }
    if (m(1, 1) > m(2, 2)) {
        const double s = std::sqrt(1.0 + m(1, 1) - m(0, 0) - m(2, 2)) * 2.0;
        return {(m(0, 1) + m(1, 0)) / s, 0.25 * s, (m(1, 2) + m(2, 1)) / s,
                (m(0, 2) - m(2, 0)) / s};
    }
    const double s = std::sqrt(1.0 + m(2, 2) - m(0, 0) - m(1, 1)) * 2.0;
    return {(m(0, 2) + m(2, 0)) / s, (m(1, 2) + m(2, 1)) / s, 0.25 * s, (m(1, 0) - m(0, 1)) / s};
}

} // namespace

Track transform_track(const Track& track, const CameraExtrinsics& pose) {
    const cv::Matx33d rotation = CoordinateTransformer::eulerToRotationMatrix(pose.rotation);
    const cv::Matx33d linear = rotation * cv::Matx33d(pose.scale[0], 0.0, 0.0, 0.0, pose.scale[1],
                                                      0.0, 0.0, 0.0, pose.scale[2]);

    Track result = track;

    const cv::Vec3d position =
        linear * cv::Vec3d(track.translation[0], track.translation[1], track.translation[2]);
    result.translation = {position[0] + pose.translation[0], position[1] + pose.translation[1],
                          position[2] + pose.translation[2]};

    const cv::Vec3d velocity =
        linear * cv::Vec3d(track.velocity[0], track.velocity[1], track.velocity[2]);
    result.velocity = {velocity[0], velocity[1], velocity[2]};

    result.rotation = matrixToQuaternion(rotation * quaternionToMatrix(track.rotation));
    return result;
}

} // namespace tracker
