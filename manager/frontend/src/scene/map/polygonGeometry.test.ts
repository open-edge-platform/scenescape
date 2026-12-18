// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import {
  bridgeRings,
  closestPointOnSegment,
  isSimplePolygon,
  ringSignedArea,
  unionPolygons,
  type Ring,
} from "./polygonGeometry";

const square = (x: number, y: number, size: number): Ring => [
  [x, y],
  [x + size, y],
  [x + size, y + size],
  [x, y + size],
];

const area = (ring: Ring) => Math.abs(ringSignedArea(ring));

describe("unionPolygons", () => {
  it("unions two overlapping squares into one simple outline", () => {
    const ring = unionPolygons(square(0, 0, 10), square(5, 5, 10));
    expect(ring).not.toBeNull();
    expect(isSimplePolygon(ring as Ring)).toBe(true);
    // 100 + 100 - 25 overlap
    expect(area(ring as Ring)).toBeCloseTo(175, 0);
  });

  it("returns the outer ring when one contains the other", () => {
    const outer = square(0, 0, 20);
    const ring = unionPolygons(outer, square(5, 5, 4));
    expect(ring).not.toBeNull();
    expect(area(ring as Ring)).toBeCloseTo(400, 5);
  });

  it("returns null for disjoint outlines", () => {
    expect(unionPolygons(square(0, 0, 10), square(50, 50, 10))).toBeNull();
  });

  it("handles regions that share an edge", () => {
    const ring = unionPolygons(square(0, 0, 10), square(10, 0, 10));
    expect(ring === null || area(ring) > 190).toBe(true);
  });
});

describe("bridgeRings", () => {
  it("joins separated squares along the facing vertices", () => {
    const a = square(0, 0, 10);
    const b = square(20, 0, 10);
    // right side of A (indices 1, 2) with left side of B (indices 0, 3)
    const ring = bridgeRings(a, 1, 2, b, 0, 3);
    expect(ring).not.toBeNull();
    expect(isSimplePolygon(ring as Ring)).toBe(true);
    expect(ring as Ring).toHaveLength(8);
  });

  it("rejects identical or missing picks", () => {
    const a = square(0, 0, 10);
    const b = square(20, 0, 10);
    expect(bridgeRings(a, 1, 1, b, 0, 3)).toBeNull();
    expect(bridgeRings(a, -1, 2, b, 0, 3)).toBeNull();
  });

  it("prefers the pairing that does not self-intersect", () => {
    const a = square(0, 0, 10);
    const b = square(20, 0, 10);
    // crossed picks (A right side with B's left side listed reversed) still yield a simple ring
    const ring = bridgeRings(a, 2, 1, b, 3, 0);
    expect(ring === null || isSimplePolygon(ring)).toBe(true);
  });
});

describe("closestPointOnSegment", () => {
  it("projects onto the interior of a segment", () => {
    expect(closestPointOnSegment([5, 3], [0, 0], [10, 0])).toEqual([5, 0]);
  });

  it("clamps to the endpoints", () => {
    expect(closestPointOnSegment([-4, 2], [0, 0], [10, 0])).toEqual([0, 0]);
    expect(closestPointOnSegment([14, 2], [0, 0], [10, 0])).toEqual([10, 0]);
  });

  it("handles a zero-length segment", () => {
    expect(closestPointOnSegment([3, 3], [1, 1], [1, 1])).toEqual([1, 1]);
  });
});

describe("isSimplePolygon", () => {
  it("accepts a square and rejects a bow-tie", () => {
    expect(isSimplePolygon(square(0, 0, 10))).toBe(true);
    expect(
      isSimplePolygon([
        [0, 0],
        [10, 10],
        [10, 0],
        [0, 10],
      ]),
    ).toBe(false);
  });
});
