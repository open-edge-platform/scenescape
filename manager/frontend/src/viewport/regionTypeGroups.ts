// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { RegionEntity, ViewportEntity } from "./types";

/** Type used when a region has no type selected. */
export const DEFAULT_REGION_TYPE = "other";

/** Group key for a region: its trimmed type, or the default type when blank. */
export function regionTypeOf(roiType: string | null | undefined): string {
  return (roiType ?? "").trim() || DEFAULT_REGION_TYPE;
}

export type RegionTypeGroup = { key: string; regions: RegionEntity[] };

/** Regions with a named type, grouped by type and sorted alphabetically. The default type is not a group. */
export function groupRegionsByType(
  entities: Iterable<ViewportEntity>,
): RegionTypeGroup[] {
  const groups = new Map<string, RegionEntity[]>();
  for (const e of entities) {
    if (e.type !== "region") {
      continue;
    }
    const key = regionTypeOf(e.roiType);
    if (key === DEFAULT_REGION_TYPE) {
      continue;
    }
    const list = groups.get(key);
    if (list) {
      list.push(e);
    } else {
      groups.set(key, [e]);
    }
  }
  return [...groups.keys()]
    .sort((a, b) => a.localeCompare(b))
    .map((key) => ({ key, regions: groups.get(key) ?? [] }));
}

/** Regions with the default type: shown as single rows outside any group. */
export function ungroupedRegions(
  entities: Iterable<ViewportEntity>,
): RegionEntity[] {
  const out: RegionEntity[] = [];
  for (const e of entities) {
    if (e.type !== "region") {
      continue;
    }
    if (regionTypeOf(e.roiType) === DEFAULT_REGION_TYPE) {
      out.push(e);
    }
  }
  return out;
}
