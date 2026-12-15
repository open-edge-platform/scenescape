// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { beforeEach, describe, expect, it, vi } from "vitest";
import { requestFitDiagnostics } from "./fitRequest";
import type { CalibratePair, CameraOptics } from "./types";

const { calculateIntrinsics } = vi.hoisted(() => ({
  calculateIntrinsics: vi.fn(),
}));

vi.mock("../../lib/rest", () => ({
  api: { calculateIntrinsics },
}));

const PAIRS: CalibratePair[] = [
  { cam: [10, 20], map: [1, 2, 0] },
  { cam: [30, 40], map: [3, 4, 0] },
  { cam: [50, 60], map: [5, 6, 0] },
  { cam: [70, 80], map: [7, 8, 0] },
];

const OPTICS: CameraOptics = {
  fx: 800,
  fy: 801,
  cx: 320,
  cy: 240,
  k1: 0.1,
  k2: 0.2,
  p1: 0.3,
  p2: 0.4,
  k3: 0.5,
  width: 640,
  height: 480,
  name: "cam",
};

beforeEach(() => {
  calculateIntrinsics.mockReset();
  calculateIntrinsics.mockResolvedValue({ mtx: [], dist: [] });
});

describe("requestFitDiagnostics", () => {
  it("fixes all nine intrinsics and omits rejectOutliers", async () => {
    await requestFitDiagnostics("token", PAIRS, OPTICS, 100);

    const [token, body] = calculateIntrinsics.mock.calls[0];
    expect(token).toBe("token");
    expect(body.fixIntrinsics).toEqual({
      fx: true,
      fy: true,
      cx: true,
      cy: true,
      k1: true,
      k2: true,
      k3: true,
      p1: true,
      p2: true,
    });
    expect(body).not.toHaveProperty("rejectOutliers");
  });

  it("maps pairs and optics to the request body", async () => {
    await requestFitDiagnostics("token", PAIRS, OPTICS, null);

    const body = calculateIntrinsics.mock.calls[0][1];
    expect(body.camPoints).toEqual([
      [10, 20],
      [30, 40],
      [50, 60],
      [70, 80],
    ]);
    expect(body.mapPoints).toEqual([
      [1, 2, 0],
      [3, 4, 0],
      [5, 6, 0],
      [7, 8, 0],
    ]);
    expect(body.intrinsics).toEqual([
      [800, 0, 320],
      [0, 801, 240],
      [0, 0, 1],
    ]);
    expect(body.distortion).toEqual([0.1, 0.2, 0.3, 0.4, 0.5]);
    expect(body.imageSize).toEqual([640, 480]);
  });

  it.each<[string, number | null, number | undefined]>([
    ["positive finite", 1000, 1000],
    ["null", null, undefined],
    ["zero", 0, undefined],
    ["negative", -5, undefined],
    ["NaN", Number.NaN, undefined],
    ["Infinity", Number.POSITIVE_INFINITY, undefined],
  ])("pixelsPerMeter for %s scale", async (_name, scale, expected) => {
    await requestFitDiagnostics("token", PAIRS, OPTICS, scale);

    expect(calculateIntrinsics.mock.calls[0][1].pixelsPerMeter).toBe(expected);
  });
});
