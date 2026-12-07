// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import { rotatePointAroundPivot } from "./osmRoi";

describe("rotatePointAroundPivot", () => {
  it("returns the point unchanged without a bearing", () => {
    expect(rotatePointAroundPivot([3, 4], [1, 1], 0)).toEqual([3, 4]);
  });

  it("rotates a quarter turn around the pivot", () => {
    const [x, y] = rotatePointAroundPivot([2, 1], [1, 1], 90);
    expect(x).toBeCloseTo(1);
    expect(y).toBeCloseTo(2);
  });
});
