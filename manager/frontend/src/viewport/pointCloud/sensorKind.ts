// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/** Same match as legacy thing/scenecamera.js POINT_CLOUD_SENSOR_NAME_RE. */
const POINT_CLOUD_SENSOR_NAME_RE = /lidar|radar|velodyne|livox|point.?cloud/i;

/**
 * True when a camera row is a point-cloud sensor (lidar / radar / …) by its
 * display name or sensor id. Such cameras stream `getpointcloud` frames
 * instead of JPEGs for map projection.
 */
export function isPointCloudSensor(
  name: string | null | undefined,
  sensorId?: string | null,
): boolean {
  return (
    POINT_CLOUD_SENSOR_NAME_RE.test(name || "") ||
    POINT_CLOUD_SENSOR_NAME_RE.test(sensorId || "")
  );
}
