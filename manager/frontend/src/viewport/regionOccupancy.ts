// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { RegionOccupancy } from "./types";

/** Server limit for the free-text region `roi_type`. */
export const REGION_TYPE_MAX_LENGTH = 150;

/** Matches the backend defaults used when a region has no sectors yet. */
export const DEFAULT_OCCUPANCY: RegionOccupancy = {
  greenMin: 0,
  yellowMin: 2,
  redMin: 5,
  rangeMax: 10,
};

export type OccupancySector = { color: string; color_min: number };

const OCCUPANCY_HEX = {
  green: "#30d158",
  yellow: "#ffd60a",
  red: "#ff453a",
  none: "#ffffff",
} as const;

/**
 * Fill color for a live count: the highest band whose minimum is at or below
 * the count; white when the count is below green or above the max. Same rule
 * as the legacy ROI coloring.
 */
export function occupancyColor(count: number, o: RegionOccupancy): string {
  if (!Number.isFinite(count) || count > o.rangeMax) {
    return OCCUPANCY_HEX.none;
  }
  let color: string = OCCUPANCY_HEX.none;
  if (count >= o.greenMin) {
    color = OCCUPANCY_HEX.green;
  }
  if (count >= o.yellowMin) {
    color = OCCUPANCY_HEX.yellow;
  }
  if (count >= o.redMin) {
    color = OCCUPANCY_HEX.red;
  }
  return color;
}

function finiteOrNull(raw: unknown): number | null {
  if (typeof raw === "number") {
    return Number.isFinite(raw) ? raw : null;
  }
  if (typeof raw === "string" && raw.trim() !== "") {
    const n = Number(raw);
    return Number.isFinite(n) ? n : null;
  }
  return null;
}

/**
 * Read green / yellow / red minimums and the max from server sector rows.
 * Missing or malformed values fall back to {@link DEFAULT_OCCUPANCY}.
 */
export function occupancyFromSectors(
  sectors: readonly OccupancySector[] | null | undefined,
  rangeMax: unknown,
): RegionOccupancy {
  const minFor = (color: string, fallback: number): number => {
    const row = sectors?.find((s) => s.color === color);
    return finiteOrNull(row?.color_min) ?? fallback;
  };
  return {
    greenMin: minFor("green", DEFAULT_OCCUPANCY.greenMin),
    yellowMin: minFor("yellow", DEFAULT_OCCUPANCY.yellowMin),
    redMin: minFor("red", DEFAULT_OCCUPANCY.redMin),
    rangeMax: finiteOrNull(rangeMax) ?? DEFAULT_OCCUPANCY.rangeMax,
  };
}

/**
 * Server sector rows in band order. The backend uses the last band whose
 * `color_min` is at or below the live count, so order must stay green → red.
 */
export function sectorsFromOccupancy(o: RegionOccupancy): OccupancySector[] {
  return [
    { color: "green", color_min: o.greenMin },
    { color: "yellow", color_min: o.yellowMin },
    { color: "red", color_min: o.redMin },
  ];
}

/**
 * First validation problem with the occupancy bands, or null when valid.
 * Thresholds must be non-decreasing: green ≤ yellow ≤ red ≤ max.
 */
export function occupancyError(o: RegionOccupancy): string | null {
  const values = [o.greenMin, o.yellowMin, o.redMin, o.rangeMax];
  if (values.some((v) => !Number.isFinite(v))) {
    return "Enter a number for every occupancy threshold.";
  }
  if (o.greenMin < 0) {
    return "Green minimum cannot be negative.";
  }
  if (o.yellowMin < o.greenMin) {
    return "Yellow minimum must be at least the green minimum.";
  }
  if (o.redMin < o.yellowMin) {
    return "Red minimum must be at least the yellow minimum.";
  }
  if (o.rangeMax < o.redMin) {
    return "Max must be at least the red minimum.";
  }
  return null;
}
