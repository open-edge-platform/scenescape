// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import {
  closestEdge,
  dropPicksFor,
  insertVertex,
  mergeRings,
  nextMergePicks,
  removeVertex,
  type MergePick,
} from "./roiEdit";
import type { Ring } from "./polygonGeometry";

const square: Ring = [
  [0, 0],
  [10, 0],
  [10, 10],
  [0, 10],
];

describe("closestEdge", () => {
  it("finds the edge and projected point nearest to the click", () => {
    const hit = closestEdge(square, [5, 2]);
    expect(hit?.index).toBe(0);
    expect(hit?.point).toEqual([5, 0]);
    expect(hit?.distance).toBeCloseTo(2);
  });

  it("includes the closing edge", () => {
    const hit = closestEdge(square, [-3, 5]);
    expect(hit?.index).toBe(3);
    expect(hit?.point).toEqual([0, 5]);
  });

  it("returns null for a degenerate ring", () => {
    expect(closestEdge([[1, 1]], [0, 0])).toBeNull();
  });
});

describe("insertVertex / removeVertex", () => {
  it("inserts after the given index without mutating the input", () => {
    const next = insertVertex(square, 0, [5, 0] as [number, number]);
    expect(next).toHaveLength(5);
    expect(next[1]).toEqual([5, 0]);
    expect(square).toHaveLength(4);
  });

  it("wraps at the closing edge", () => {
    const next = insertVertex(square, 3, [0, 5] as [number, number]);
    expect(next[4]).toEqual([0, 5]);
  });

  it("removes a vertex while at least three remain", () => {
    expect(removeVertex(square, 1)).toEqual([square[0], square[2], square[3]]);
  });

  it("refuses to drop below three vertices or for a bad index", () => {
    expect(
      removeVertex(
        [
          [0, 0],
          [1, 0],
          [0, 1],
        ],
        0,
      ),
    ).toBeNull();
    expect(removeVertex(square, 9)).toBeNull();
  });
});

describe("removeVertex with a custom minimum", () => {
  it("drops to two vertices when the minimum is two", () => {
    const triangle: Ring = [
      [0, 0],
      [1, 0],
      [0, 1],
    ];
    expect(removeVertex(triangle, 0, 2)).toEqual([triangle[1], triangle[2]]);
  });

  it("refuses to go below the custom minimum", () => {
    expect(
      removeVertex(
        [
          [0, 0],
          [1, 0],
        ],
        0,
        2,
      ),
    ).toBeNull();
  });
});

describe("nextMergePicks", () => {
  const pick = (uuid: string, index: number): MergePick => ({ uuid, index });

  it("collects two picks on one region, then two on another", () => {
    let state = nextMergePicks([], pick("a", 0));
    state = nextMergePicks(state.picks, pick("a", 1));
    state = nextMergePicks(state.picks, pick("b", 2));
    expect(state.ready).toBe(false);
    state = nextMergePicks(state.picks, pick("b", 3));
    expect(state.ready).toBe(true);
    expect(state.picks).toHaveLength(4);
  });

  it("toggles a picked vertex off", () => {
    const first = nextMergePicks([], pick("a", 0));
    const again = nextMergePicks(first.picks, pick("a", 0));
    expect(again.picks).toEqual([]);
  });

  it("ignores a second pick on a different region", () => {
    const first = nextMergePicks([], pick("a", 0));
    const other = nextMergePicks(first.picks, pick("b", 0));
    expect(other.picks).toEqual(first.picks);
  });

  it("ignores a third pick on the first region", () => {
    const two = nextMergePicks(
      nextMergePicks([], pick("a", 0)).picks,
      pick("a", 1),
    );
    const third = nextMergePicks(two.picks, pick("a", 2));
    expect(third.picks).toEqual(two.picks);
  });

  it("ignores a fourth pick on a different region than the third", () => {
    const picks = [pick("a", 0), pick("a", 1), pick("b", 0)];
    expect(nextMergePicks(picks, pick("c", 0)).picks).toEqual(picks);
  });

  it("drops picks belonging to a region", () => {
    expect(dropPicksFor([pick("a", 0), pick("b", 1)], "a")).toEqual([
      pick("b", 1),
    ]);
  });
});

describe("mergeRings", () => {
  it("unions overlapping regions", () => {
    const b: Ring = square.map(([x, y]) => [x + 5, y + 5]);
    const ring = mergeRings(square, [0, 1], b, [0, 1]);
    expect(ring).not.toBeNull();
    expect((ring as Ring).length).toBeGreaterThanOrEqual(6);
  });

  it("bridges separated regions along the picked vertices", () => {
    const b: Ring = square.map(([x, y]) => [x + 30, y]);
    const ring = mergeRings(square, [1, 2], b, [0, 3]);
    expect(ring).toHaveLength(8);
  });

  it("returns null when the picks cannot form a simple outline", () => {
    const b: Ring = square.map(([x, y]) => [x + 30, y]);
    expect(mergeRings(square, [1, 1], b, [0, 3])).toBeNull();
  });
});
