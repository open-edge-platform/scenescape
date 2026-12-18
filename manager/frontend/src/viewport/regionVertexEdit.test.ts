// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it, vi } from "vitest";

// geometrySync pulls in the geometry model, which touches document/window.
vi.stubGlobal("document", { getElementById: () => null });
vi.stubGlobal("window", { dispatchEvent: () => undefined });

import {
  edgeInsertion,
  mergeRegionPicks,
  nearestPointIndex,
  validMergePicks,
} from "./regionVertexEdit";
import type { Ring } from "../scene/map/polygonGeometry";
import type { RegionEntity, ViewportEntity } from "./types";

const square: Ring = [
  [0, 0],
  [10, 0],
  [10, 10],
  [0, 10],
];

function region(id: string, points: Ring): RegionEntity {
  return { id, type: "region", name: id, points } as unknown as RegionEntity;
}

describe("nearestPointIndex", () => {
  it("returns the closest point within the radius", () => {
    expect(nearestPointIndex(square, [9, 1], 3)).toBe(1);
  });

  it("returns null when nothing is close enough", () => {
    expect(nearestPointIndex(square, [5, 5], 3)).toBeNull();
  });
});

describe("edgeInsertion", () => {
  it("adds a point on the nearest edge at the clicked ground position", () => {
    const hit = edgeInsertion(square, square, [5, 1], [5, 0.4], 3, 2);
    expect(hit).toEqual({ after: 0, point: [5, 0] });
  });

  it("wraps to the closing edge", () => {
    const hit = edgeInsertion(square, square, [1, 5], [0.2, 5], 3, 2);
    expect(hit).toEqual({ after: 3, point: [0, 5] });
  });

  it("ignores clicks far from every edge", () => {
    expect(edgeInsertion(square, square, [5, 5], [5, 5], 3, 2)).toBeNull();
  });

  it("ignores clicks on an existing point", () => {
    expect(edgeInsertion(square, square, [10, 0.5], [10, 0], 3, 2)).toBeNull();
  });

  it("splits the only segment of a two-point tripwire", () => {
    const wire: Ring = [
      [0, 0],
      [10, 0],
    ];
    const hit = edgeInsertion(wire, wire, [5, 1], [5, 0.4], 3, 2, false);
    expect(hit).toEqual({ after: 0, point: [5, 0] });
  });

  it("has no closing edge for an open tripwire", () => {
    const wire: Ring = [
      [0, 0],
      [10, 0],
      [10, 10],
    ];
    expect(edgeInsertion(wire, wire, [5, 5], [5, 5], 3, 2, false)).toBeNull();
  });
});

describe("validMergePicks", () => {
  const entities: Record<string, ViewportEntity> = {
    a: region("a", square),
    b: region("b", square),
    cam: { id: "cam", type: "camera" } as unknown as ViewportEntity,
  };
  const picks = [
    { uuid: "a", index: 0 },
    { uuid: "a", index: 1 },
  ];

  it("keeps picks while a region is selected, even another region", () => {
    expect(validMergePicks(picks, entities, "a")).toBe(picks);
    expect(validMergePicks(picks, entities, "b")).toBe(picks);
  });

  it("drops every pick when no region is selected", () => {
    expect(validMergePicks(picks, entities, null)).toEqual([]);
    expect(validMergePicks(picks, entities, "cam")).toEqual([]);
  });

  it("drops picks on missing regions or points that no longer exist", () => {
    const stale = [
      ...picks,
      { uuid: "gone", index: 0 },
      { uuid: "b", index: 9 },
    ];
    expect(validMergePicks(stale, entities, "a")).toEqual(picks);
  });
});

describe("mergeRegionPicks", () => {
  const picksFor = (a: [number, number], b: [number, number]) => [
    { uuid: "a", index: a[0] },
    { uuid: "a", index: a[1] },
    { uuid: "b", index: b[0] },
    { uuid: "b", index: b[1] },
  ];

  it("unions overlapping regions into the first and drops the second", () => {
    const entities = {
      a: region("a", square),
      b: region(
        "b",
        square.map(([x, y]) => [x + 5, y + 5]),
      ),
    };
    const merged = mergeRegionPicks(entities, picksFor([0, 1], [0, 1]));
    expect(merged?.removeId).toBe("b");
    expect(merged?.keep.id).toBe("a");
    expect(merged?.keep.points.length).toBeGreaterThanOrEqual(6);
    expect(merged?.keep.min).toEqual([0, 0]);
    expect(merged?.keep.max).toEqual([15, 15]);
  });

  it("bridges separated regions along the picked points", () => {
    const entities = {
      a: region("a", square),
      b: region(
        "b",
        square.map(([x, y]) => [x + 30, y]),
      ),
    };
    const merged = mergeRegionPicks(entities, picksFor([1, 2], [0, 3]));
    expect(merged?.keep.points).toHaveLength(8);
  });

  it("needs four picks on two different regions", () => {
    const entities = { a: region("a", square), b: region("b", square) };
    expect(
      mergeRegionPicks(entities, picksFor([0, 1], [0, 1]).slice(0, 3)),
    ).toBeNull();
    expect(
      mergeRegionPicks(entities, [
        { uuid: "a", index: 0 },
        { uuid: "a", index: 1 },
        { uuid: "a", index: 2 },
        { uuid: "a", index: 3 },
      ]),
    ).toBeNull();
  });

  it("returns null when the points cannot form a simple outline", () => {
    const entities = {
      a: region("a", square),
      b: region(
        "b",
        square.map(([x, y]) => [x + 30, y]),
      ),
    };
    expect(mergeRegionPicks(entities, picksFor([1, 1], [0, 3]))).toBeNull();
  });
});
