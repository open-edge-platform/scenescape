// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import {
  groupTripwiresByType,
  tripwireGroupColor,
  tripwireTypeOf,
  UNGROUPED_TRIPWIRE_COLOR,
  ungroupedTripwires,
} from "./tripwireTypeGroups";
import type { TripwireEntity, ViewportEntity } from "./types";

function wire(id: string, tripwireType: string): TripwireEntity {
  return {
    id,
    type: "tripwire",
    name: id,
    visible: true,
    points: [
      [0, 0],
      [1, 0],
    ],
    a: [0, 0],
    b: [1, 0],
    color: UNGROUPED_TRIPWIRE_COLOR,
    tripwireType,
    osmDerived: false,
  };
}

describe("tripwireTypeOf", () => {
  it("trims a set type and treats blank as ungrouped", () => {
    expect(tripwireTypeOf("  Vehicle ")).toBe("Vehicle");
    expect(tripwireTypeOf("   ")).toBe("");
    expect(tripwireTypeOf(null)).toBe("");
    expect(tripwireTypeOf(undefined)).toBe("");
  });
});

describe("tripwireGroupColor", () => {
  it("uses the creation orange for a blank type", () => {
    expect(tripwireGroupColor("")).toBe("#ff9f0a");
    expect(tripwireGroupColor("  ")).toBe(UNGROUPED_TRIPWIRE_COLOR);
    expect(tripwireGroupColor(null)).toBe(UNGROUPED_TRIPWIRE_COLOR);
  });

  it("is a stable hex color per type, ignoring case and padding", () => {
    const color = tripwireGroupColor("Vehicle");
    expect(color).toMatch(/^#[0-9a-f]{6}$/);
    expect(tripwireGroupColor(" vehicle ")).toBe(color);
    expect(color).not.toBe(UNGROUPED_TRIPWIRE_COLOR);
  });
});

describe("groupTripwiresByType", () => {
  it("groups named types alphabetically and leaves blank types out", () => {
    const entities: ViewportEntity[] = [
      wire("t1", "Vehicle"),
      wire("t2", ""),
      wire("t3", "Door"),
      wire("t4", " Vehicle "),
      { id: "r1", type: "region" } as unknown as ViewportEntity,
    ];
    const groups = groupTripwiresByType(entities);
    expect(groups.map((g) => g.key)).toEqual(["Door", "Vehicle"]);
    expect(groups[1].tripwires.map((t) => t.id)).toEqual(["t1", "t4"]);
  });
});

describe("ungroupedTripwires", () => {
  it("returns only tripwires with a blank type", () => {
    const entities: ViewportEntity[] = [
      wire("t1", "Vehicle"),
      wire("t2", ""),
      wire("t3", "   "),
      { id: "r1", type: "region" } as unknown as ViewportEntity,
    ];
    expect(ungroupedTripwires(entities).map((t) => t.id)).toEqual(["t2", "t3"]);
  });
});
