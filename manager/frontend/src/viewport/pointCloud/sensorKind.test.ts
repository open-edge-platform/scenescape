// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import { isPointCloudSensor } from "./sensorKind";

describe("isPointCloudSensor", () => {
  it.each([
    ["Lidar north", undefined],
    ["Front RADAR", null],
    ["velodyne-1", ""],
    ["Livox Mid", undefined],
    ["pointcloud cam", undefined],
    ["Point Cloud 2", undefined],
    ["point_cloud", undefined],
  ])("matches name %s", (name, sensorId) => {
    expect(isPointCloudSensor(name, sensorId)).toBe(true);
  });

  it("matches on sensor id when the name is generic", () => {
    expect(isPointCloudSensor("Dock sensor", "lidar_dock_01")).toBe(true);
  });

  it("rejects ordinary cameras", () => {
    expect(isPointCloudSensor("Camera 1", "camera1")).toBe(false);
    expect(isPointCloudSensor("atag-qcam1", "atag-qcam1")).toBe(false);
  });

  it("handles missing values", () => {
    expect(isPointCloudSensor("", undefined)).toBe(false);
    expect(isPointCloudSensor(null, null)).toBe(false);
    expect(isPointCloudSensor(undefined)).toBe(false);
  });
});
