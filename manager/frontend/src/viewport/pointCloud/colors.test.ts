// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import {
  FLAT_POINT_CLOUD_COLOR,
  INTENSITY_RANGE_SMOOTHING,
  createIntensityRange,
  heatColor,
  intensityToColors,
} from "./colors";

describe("heatColor", () => {
  it("runs blue → cyan → green → yellow → red", () => {
    expect(heatColor(0)).toEqual([0, 0, 1]);
    expect(heatColor(0.25)).toEqual([0, 1, 1]);
    expect(heatColor(0.5)).toEqual([0, 1, 0]);
    expect(heatColor(0.75)).toEqual([1, 1, 0]);
    expect(heatColor(1)).toEqual([1, 0, 0]);
  });

  it("clamps out-of-range and non-finite input", () => {
    expect(heatColor(-3)).toEqual([0, 0, 1]);
    expect(heatColor(7)).toEqual([1, 0, 0]);
    expect(heatColor(Number.NaN)).toEqual([0, 0, 1]);
  });
});

describe("intensityToColors", () => {
  it("maps the frame min to blue and max to red on the first frame", () => {
    const range = createIntensityRange();
    const colors = intensityToColors(new Float32Array([10, 20]), range);
    expect(Array.from(colors.subarray(0, 3))).toEqual([0, 0, 1]);
    expect(Array.from(colors.subarray(3, 6))).toEqual([1, 0, 0]);
    expect(range).toEqual({ min: 10, max: 20 });
  });

  it("smooths the range across frames", () => {
    const range = createIntensityRange();
    intensityToColors(new Float32Array([0, 10]), range);
    intensityToColors(new Float32Array([0, 20]), range);
    expect(range.min).toBe(0);
    expect(range.max).toBeCloseTo(
      10 * (1 - INTENSITY_RANGE_SMOOTHING) + 20 * INTENSITY_RANGE_SMOOTHING,
    );
  });

  it("falls back to a 0–1 range for flat or non-finite frames", () => {
    const range = createIntensityRange();
    const colors = intensityToColors(new Float32Array([5, 5]), range);
    expect(range).toEqual({ min: 0, max: 1 });
    // 5 is above the fallback max → red.
    expect(Array.from(colors.subarray(0, 3))).toEqual([1, 0, 0]);
    const nanRange = createIntensityRange();
    const nanColors = intensityToColors(
      new Float32Array([Number.NaN]),
      nanRange,
    );
    expect(Array.from(nanColors)).toEqual([0, 0, 1]);
  });

  it("honors count and reuses an output buffer with room", () => {
    const out = new Float32Array(12);
    const colors = intensityToColors(
      new Float32Array([0, 1, 99]),
      createIntensityRange(),
      2,
      out,
    );
    expect(colors).toBe(out);
    expect(Array.from(out.subarray(0, 6))).toEqual([0, 0, 1, 1, 0, 0]);
  });

  it("exposes the flat xyz-only tint", () => {
    expect(FLAT_POINT_CLOUD_COLOR).toBe(0x00e5ff);
  });
});
