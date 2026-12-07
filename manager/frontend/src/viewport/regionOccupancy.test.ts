// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import {
  DEFAULT_OCCUPANCY,
  occupancyError,
  occupancyFromSectors,
  sectorsFromOccupancy,
} from "./regionOccupancy";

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
      occupancyError({ greenMin: Number.NaN, yellowMin: 2, redMin: 5, rangeMax: 10 }),
    ).toBe("Enter a number for every occupancy threshold.");
  });
});
