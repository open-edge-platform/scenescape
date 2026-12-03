// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { afterEach, describe, expect, it } from "vitest";
import {
  metersToPixels,
  pixelsToMeters,
  setMapOrigin,
} from "./coords";

describe("map origin", () => {
  afterEach(() => setMapOrigin(null));

  it("keeps the zero-origin conventions", () => {
    expect(metersToPixels(2, 3, 100, 1000)).toEqual([200, 700]);
    expect(pixelsToMeters(200, 700, 100, 1000)).toEqual([2, 3]);
  });

  it("offsets conversions by the map image origin", () => {
    setMapOrigin([-5, 4]);
    expect(metersToPixels(-3, 6, 100, 1000)).toEqual([200, 800]);
    expect(pixelsToMeters(200, 800, 100, 1000)).toEqual([-3, 6]);
  });

  it("round-trips for a non-zero origin", () => {
    setMapOrigin([1.5, -2.25]);
    const [px, py] = metersToPixels(7, 8, 50, 640);
    const [mx, my] = pixelsToMeters(px, py, 50, 640);
    expect(mx).toBeCloseTo(7);
    expect(my).toBeCloseTo(8);
  });

  it("ignores non-finite origin values", () => {
    setMapOrigin([Number.NaN, "x"]);
    expect(metersToPixels(1, 1, 10, 100)).toEqual([10, 90]);
  });
});
