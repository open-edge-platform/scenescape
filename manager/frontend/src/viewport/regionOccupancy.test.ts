// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import {
  DEFAULT_OCCUPANCY,
  occupancyColor,
  occupancyError,
  occupancyFromSectors,
  sectorsFromOccupancy,
} from "./regionOccupancy";

describe("occupancyColor", () => {
  const o = { greenMin: 1, yellowMin: 3, redMin: 6, rangeMax: 9 };

  it("picks the highest band at or below the count", () => {
    expect(occupancyColor(1, o)).toBe("#30d158");
    expect(occupancyColor(3, o)).toBe("#ffd60a");
    expect(occupancyColor(6, o)).toBe("#ff453a");
    expect(occupancyColor(9, o)).toBe("#ff453a");
  });

  it("is white below green and above the max", () => {
    expect(occupancyColor(0, o)).toBe("#ffffff");
    expect(occupancyColor(10, o)).toBe("#ffffff");
    expect(occupancyColor(Number.NaN, o)).toBe("#ffffff");
  });

  it("is green for an empty region with the default bands", () => {
    expect(occupancyColor(0, DEFAULT_OCCUPANCY)).toBe("#30d158");
  });
});

describe("occupancyFromSectors / sectorsFromOccupancy", () => {
  it("round-trips bands written in green, yellow, red order", () => {
    const o = { greenMin: 1, yellowMin: 3, redMin: 6, rangeMax: 9 };
    const sectors = sectorsFromOccupancy(o);
    expect(sectors.map((s) => s.color)).toEqual(["green", "yellow", "red"]);
    expect(occupancyFromSectors(sectors, 9)).toEqual(o);
  });

  it("falls back to defaults when sectors or max are missing", () => {
    expect(occupancyFromSectors(undefined, undefined)).toEqual(
      DEFAULT_OCCUPANCY,
    );
    expect(occupancyFromSectors([], null)).toEqual(DEFAULT_OCCUPANCY);
  });

  it("ignores non-numeric server values and uses defaults", () => {
    expect(
      occupancyFromSectors([{ color: "green", color_min: Number.NaN }], "abc"),
    ).toEqual(DEFAULT_OCCUPANCY);
  });
});

describe("occupancyError", () => {
  it("accepts ordered thresholds, including equal bands", () => {
    expect(occupancyError(DEFAULT_OCCUPANCY)).toBeNull();
    expect(
      occupancyError({ greenMin: 0, yellowMin: 0, redMin: 0, rangeMax: 0 }),
    ).toBeNull();
  });

  it("rejects a negative green minimum", () => {
    expect(
      occupancyError({ greenMin: -1, yellowMin: 2, redMin: 5, rangeMax: 10 }),
    ).toBe("Green minimum cannot be negative.");
  });

  it("rejects a yellow minimum below green", () => {
    expect(
      occupancyError({ greenMin: 3, yellowMin: 2, redMin: 5, rangeMax: 10 }),
    ).toBe("Yellow minimum must be at least the green minimum.");
  });

  it("rejects a red minimum below yellow", () => {
    expect(
      occupancyError({ greenMin: 0, yellowMin: 4, redMin: 3, rangeMax: 10 }),
    ).toBe("Red minimum must be at least the yellow minimum.");
  });

  it("rejects a max below the red minimum", () => {
    expect(
      occupancyError({ greenMin: 0, yellowMin: 2, redMin: 5, rangeMax: 4 }),
    ).toBe("Max must be at least the red minimum.");
  });

  it("rejects non-finite values", () => {
    expect(
      occupancyError({
        greenMin: Number.NaN,
        yellowMin: 2,
        redMin: 5,
        rangeMax: 10,
      }),
    ).toBe("Enter a number for every occupancy threshold.");
  });
});
