// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it, vi } from "vitest";

// geometrySync pulls in the geometry model, which touches document/window.
vi.stubGlobal("document", { getElementById: () => null });
vi.stubGlobal("window", { dispatchEvent: () => undefined });

import {
  edgeInsertion,
  mergeRegionPicks,
  mergeTripwirePicks,
  nearestPointIndex,
  nextTripwirePicks,
  validMergePicks,
} from "./regionVertexEdit";
import type { Ring } from "../scene/map/polygonGeometry";
import type { MergePick } from "../scene/map/roiEdit";
import type { RegionEntity, TripwireEntity, ViewportEntity } from "./types";

const square: Ring = [
  [0, 0],
  [10, 0],
  [10, 10],
  [0, 10],
];

function region(id: string, points: Ring): RegionEntity {
  return { id, type: "region", name: id, points } as unknown as RegionEntity;
}

function tripwire(id: string, points: Ring): TripwireEntity {
  return {
    id,
    type: "tripwire",
    name: id,
    points,
    a: points[0],
    b: points[points.length - 1],
  } as unknown as TripwireEntity;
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

describe("open polyline edgeInsertion (tripwires)", () => {
  const elbow: Ring = [
    [0, 0],
    [10, 0],
    [10, 10],
  ];

  it("adds a point on an interior segment", () => {
    const hit = edgeInsertion(elbow, elbow, [5, 1], [5, 0.4], 3, 2, false);
    expect(hit).toEqual({ after: 0, point: [5, 0] });
  });

  it("has no closing edge from the last point back to the first", () => {
    // [6, 6] lies on the closing diagonal only; the open line must ignore it.
    expect(edgeInsertion(elbow, elbow, [6, 6], [6, 6], 3, 2, false)).toBeNull();
    expect(edgeInsertion(elbow, elbow, [6, 6], [6, 6], 3, 2)).toEqual({
      after: 2,
      point: [6, 6],
    });
  });

  it("works for a two-point tripwire", () => {
    const line: Ring = [
      [0, 0],
      [10, 0],
    ];
    const hit = edgeInsertion(line, line, [5, 1], [5, 0.4], 3, 2, false);
    expect(hit).toEqual({ after: 0, point: [5, 0] });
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

describe("validMergePicks for tripwires", () => {
  const entities: Record<string, ViewportEntity> = {
    t1: tripwire("t1", [
      [0, 0],
      [10, 0],
    ]),
    t2: tripwire("t2", [
      [20, 0],
      [30, 0],
    ]),
    a: region("a", square),
  };
  const picks = [{ uuid: "t1", index: 0 }];

  it("keeps tripwire picks while a tripwire is selected, even another one", () => {
    expect(validMergePicks(picks, entities, "t1")).toBe(picks);
    expect(validMergePicks(picks, entities, "t2")).toBe(picks);
  });

  it("drops tripwire picks when a region is selected", () => {
    expect(validMergePicks(picks, entities, "a")).toEqual([]);
  });

  it("drops region picks when a tripwire is selected", () => {
    const regionPicks = [{ uuid: "a", index: 0 }];
    expect(validMergePicks(regionPicks, entities, "t1")).toEqual([]);
  });
});

describe("nextTripwirePicks", () => {
  it("records the first pick and reports not ready", () => {
    const res = nextTripwirePicks([], { uuid: "t1", index: 0 });
    expect(res).toEqual({ picks: [{ uuid: "t1", index: 0 }], ready: false });
  });

  it("is ready with one point on each of two tripwires", () => {
    const first = [{ uuid: "t1", index: 0 }];
    const res = nextTripwirePicks(first, { uuid: "t2", index: 1 });
    expect(res.ready).toBe(true);
    expect(res.picks).toEqual([
      { uuid: "t1", index: 0 },
      { uuid: "t2", index: 1 },
    ]);
  });

  it("unpicks a point that is already picked", () => {
    const res = nextTripwirePicks([{ uuid: "t1", index: 0 }], {
      uuid: "t1",
      index: 0,
    });
    expect(res).toEqual({ picks: [], ready: false });
  });

  it("rejects a second point on the same tripwire", () => {
    const first = [{ uuid: "t1", index: 0 }];
    expect(nextTripwirePicks(first, { uuid: "t1", index: 1 }).picks).toBe(
      first,
    );
  });

  it("rejects a third tripwire", () => {
    const full = [
      { uuid: "t1", index: 0 },
      { uuid: "t2", index: 0 },
    ];
    expect(nextTripwirePicks(full, { uuid: "t3", index: 0 }).picks).toBe(full);
  });
});

describe("mergeTripwirePicks", () => {
  const entities: Record<string, ViewportEntity> = {
    t1: tripwire("t1", [
      [0, 0],
      [10, 0],
    ]),
    t2: tripwire("t2", [
      [12, 0],
      [20, 0],
    ]),
  };

  it("joins the picked ends with a wall between them", () => {
    const apart = {
      t1: tripwire("t1", [
        [0, 0],
        [10, 0],
      ]),
      t2: tripwire("t2", [
        [12, 4],
        [20, 4],
      ]),
    };
    const merged = mergeTripwirePicks(apart, [
      { uuid: "t1", index: 1 },
      { uuid: "t2", index: 0 },
    ]);
    expect(merged?.removeId).toBe("t2");
    expect(merged?.keep.id).toBe("t1");
    expect(merged?.keep.points).toEqual([
      [0, 0],
      [10, 0],
      [12, 4],
      [20, 4],
    ]);
    expect(merged?.keep.a).toEqual([0, 0]);
    expect(merged?.keep.b).toEqual([20, 4]);
  });

  it("keeps the first tripwire's direction when its start is picked", () => {
    const apart = {
      t1: tripwire("t1", [
        [0, 0],
        [10, 0],
      ]),
      t2: tripwire("t2", [
        [12, 4],
        [20, 4],
      ]),
    };
    const merged = mergeTripwirePicks(apart, [
      { uuid: "t1", index: 0 },
      { uuid: "t2", index: 1 },
    ]);
    expect(merged?.keep.points).toEqual([
      [12, 4],
      [20, 4],
      [0, 0],
      [10, 0],
    ]);
    expect(merged?.keep.a).toEqual([12, 4]);
    expect(merged?.keep.b).toEqual([10, 0]);
  });

  it("keeps the first tripwire's name and type", () => {
    const named = {
      t1: { ...entities.t1, name: "Left", tripwireType: "Road" },
      t2: entities.t2,
    } as unknown as Record<string, ViewportEntity>;
    const merged = mergeTripwirePicks(named, [
      { uuid: "t1", index: 1 },
      { uuid: "t2", index: 0 },
    ]);
    expect(merged?.keep.name).toBe("Left");
    expect(merged?.keep.tripwireType).toBe("Road");
  });

  it("rejects a pick on a middle point", () => {
    const bent = {
      t1: tripwire("t1", [
        [0, 0],
        [5, 3],
        [10, 0],
      ]),
      t2: entities.t2,
    };
    expect(
      mergeTripwirePicks(bent, [
        { uuid: "t1", index: 1 },
        { uuid: "t2", index: 0 },
      ]),
    ).toBeNull();
  });

  it("rejects a join that retraces a segment of the first tripwire", () => {
    const retrace = {
      t1: tripwire("t1", [
        [0, 0],
        [10, 0],
      ]),
      t2: tripwire("t2", [
        [10, 0],
        [5, 0],
      ]),
    };
    expect(
      mergeTripwirePicks(retrace, [
        { uuid: "t1", index: 1 },
        { uuid: "t2", index: 0 },
      ]),
    ).toBeNull();
  });

  it("keeps every point of a longer tripwire when joined at its end", () => {
    const bent = {
      t1: tripwire("t1", [
        [0, 0],
        [5, 3],
        [10, 0],
      ]),
      t2: entities.t2,
    };
    const merged = mergeTripwirePicks(bent, [
      { uuid: "t1", index: 2 },
      { uuid: "t2", index: 0 },
    ]);
    expect(merged?.keep.points).toEqual([
      [0, 0],
      [5, 3],
      [10, 0],
      [12, 0],
      [20, 0],
    ]);
  });

  it("rejects a join whose wall would cross the tripwire itself", () => {
    const crossing = {
      t1: tripwire("t1", [
        [0, 0],
        [10, 0],
        [10, 10],
      ]),
      t2: tripwire("t2", [
        [20, 5],
        [30, 5],
      ]),
    };
    expect(
      mergeTripwirePicks(crossing, [
        { uuid: "t1", index: 0 },
        { uuid: "t2", index: 0 },
      ]),
    ).toBeNull();
  });

  it.each<[string, Ring, Ring, MergePick[]]>([
    [
      "a fold-back at the end of the first",
      [
        [0, 0],
        [10, 0],
      ],
      [
        [10, 0],
        [5, 0],
      ],
      [
        { uuid: "t1", index: 1 },
        { uuid: "t2", index: 0 },
      ],
    ],
    [
      "a fold-back at the start of the first",
      [
        [0, 0],
        [10, 0],
      ],
      [
        [0, 0],
        [5, 0],
      ],
      [
        { uuid: "t1", index: 0 },
        { uuid: "t2", index: 0 },
      ],
    ],
  ])("rejects %s", (_name, first, second, picks) => {
    const pair = {
      t1: tripwire("t1", first),
      t2: tripwire("t2", second),
    };
    expect(mergeTripwirePicks(pair, picks)).toBeNull();
  });

  it.each<[string, Ring, Ring, MergePick[], Ring]>([
    [
      "a right-angle turn",
      [
        [0, 0],
        [10, 0],
      ],
      [
        [10, 0],
        [10, 10],
      ],
      [
        { uuid: "t1", index: 1 },
        { uuid: "t2", index: 0 },
      ],
      [
        [0, 0],
        [10, 0],
        [10, 10],
      ],
    ],
    [
      "a straight continuation",
      [
        [0, 0],
        [10, 0],
      ],
      [
        [10, 0],
        [20, 0],
      ],
      [
        { uuid: "t1", index: 1 },
        { uuid: "t2", index: 0 },
      ],
      [
        [0, 0],
        [10, 0],
        [20, 0],
      ],
    ],
    [
      "a right-angle turn at the first's start",
      [
        [0, 0],
        [10, 0],
      ],
      [
        [0, 10],
        [0, 0],
      ],
      [
        { uuid: "t1", index: 0 },
        { uuid: "t2", index: 1 },
      ],
      [
        [0, 10],
        [0, 0],
        [10, 0],
      ],
    ],
  ])("accepts %s", (_name, first, second, picks, expected) => {
    const pair = {
      t1: tripwire("t1", first),
      t2: tripwire("t2", second),
    };
    expect(mergeTripwirePicks(pair, picks)?.keep.points).toEqual(expected);
  });

  it("needs exactly two picks on two different tripwires", () => {
    expect(mergeTripwirePicks(entities, [{ uuid: "t1", index: 0 }])).toBeNull();
    expect(
      mergeTripwirePicks(entities, [
        { uuid: "t1", index: 0 },
        { uuid: "t1", index: 1 },
      ]),
    ).toBeNull();
  });

  it("merges coincident picks into one point", () => {
    const touching = {
      t1: tripwire("t1", [
        [0, 0],
        [10, 0],
      ]),
      t2: tripwire("t2", [
        [10, 0],
        [20, 5],
      ]),
    };
    const result = mergeTripwirePicks(touching, [
      { uuid: "t1", index: 1 },
      { uuid: "t2", index: 0 },
    ]);
    expect(result?.removeId).toBe("t2");
    expect(result?.keep.points).toEqual([
      [0, 0],
      [10, 0],
      [20, 5],
    ]);
  });
});
