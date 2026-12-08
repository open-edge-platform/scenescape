// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import {
  DEFAULT_REGION_TYPE,
  groupRegionsByType,
  regionTypeOf,
  ungroupedRegions,
} from "./regionTypeGroups";
import type { RegionEntity, ViewportEntity } from "./types";

function region(id: string, roiType: string): RegionEntity {
  return { id, type: "region", roiType } as unknown as RegionEntity;
}

describe("regionTypeOf", () => {
  it("falls back to the default type when blank", () => {
    expect(regionTypeOf("")).toBe(DEFAULT_REGION_TYPE);
    expect(regionTypeOf("   ")).toBe(DEFAULT_REGION_TYPE);
    expect(regionTypeOf(null)).toBe(DEFAULT_REGION_TYPE);
    expect(regionTypeOf(undefined)).toBe(DEFAULT_REGION_TYPE);
  });

  it("trims a set type", () => {
    expect(regionTypeOf("  Checkout ")).toBe("Checkout");
  });
});

describe("groupRegionsByType", () => {
  it("groups named types alphabetically and leaves the default type out", () => {
    const entities: ViewportEntity[] = [
      region("r1", "Checkout"),
      region("r2", ""),
      region("r3", "Aisle"),
      region("r4", "Checkout"),
      { id: "t1", type: "tripwire" } as unknown as ViewportEntity,
    ];
    const groups = groupRegionsByType(entities);
    expect(groups.map((g) => g.key)).toEqual(["Aisle", "Checkout"]);
    expect(groups[1].regions.map((r) => r.id)).toEqual(["r1", "r4"]);
  });

  it("returns no groups without regions", () => {
    expect(groupRegionsByType([])).toEqual([]);
  });
});

describe("ungroupedRegions", () => {
  it("returns default-type regions as individual entries", () => {
    const entities: ViewportEntity[] = [
      region("r1", "Checkout"),
      region("r2", ""),
      region("r3", "  "),
      { id: "t1", type: "tripwire" } as unknown as ViewportEntity,
    ];
    expect(ungroupedRegions(entities).map((r) => r.id)).toEqual(["r2", "r3"]);
  });
});
