// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import {
  anchorTooFar,
  distanceKm,
  headingFromOffset,
  MAX_ANCHOR_DISTANCE_KM,
  normalizeHeading,
  parseAnchorDraft,
} from "./glbAlignment";

describe("parseAnchorDraft", () => {
  it("accepts in-range values and wraps the heading into [0, 360)", () => {
    expect(
      parseAnchorDraft({ lat: "45.5", lng: "-122.6", heading: "-90" }),
    ).toEqual({ anchor: { lat: 45.5, lng: -122.6, heading_deg: 270 } });
  });

  it.each([
    [{ lat: "", lng: "0", heading: "0" }, "Latitude"],
    [{ lat: "91", lng: "0", heading: "0" }, "Latitude"],
    [{ lat: "0", lng: "181", heading: "0" }, "Longitude"],
    [{ lat: "0", lng: "0", heading: "north" }, "Heading"],
  ])("rejects %j with a message about %s", (draft, field) => {
    const parsed = parseAnchorDraft(draft);
    expect("error" in parsed && parsed.error.startsWith(field)).toBe(true);
  });
});

describe("distance and limits", () => {
  it("measures one degree of latitude as about 111 km", () => {
    expect(distanceKm({ lat: 0, lng: 0 }, { lat: 1, lng: 0 })).toBeCloseTo(111.19, 1);
  });

  it("flags anchors beyond the server limit only when a centre is known", () => {
    expect(MAX_ANCHOR_DISTANCE_KM).toBe(50);
    expect(anchorTooFar({ lat: 0.6, lng: 0 }, { lat: 0, lng: 0 })).toBe(true);
    expect(anchorTooFar({ lat: 0.4, lng: 0 }, { lat: 0, lng: 0 })).toBe(false);
    expect(anchorTooFar({ lat: 80, lng: 0 }, null)).toBe(false);
  });
});

describe("heading", () => {
  it("normalizes headings to [0, 360)", () => {
    expect(normalizeHeading(360)).toBe(0);
    expect(normalizeHeading(-1)).toBe(359);
  });

  it("measures clockwise from north on screen", () => {
    expect(headingFromOffset(0, -1)).toBeCloseTo(0);
    expect(headingFromOffset(1, 0)).toBeCloseTo(90);
    expect(headingFromOffset(0, 1)).toBeCloseTo(180);
    expect(headingFromOffset(-1, 0)).toBeCloseTo(270);
  });
});
