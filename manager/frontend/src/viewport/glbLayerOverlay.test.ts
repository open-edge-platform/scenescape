// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import { invertMatrix4, latLngAltToEcef } from "../lib/geoCoords";
import { glbAnchorFromGround, glbGroundPlacement } from "./glbLayerOverlay";

/** Local frame at (lat0, lng0): +X east, +Y north, +Z up. */
function enuTrs(lat0: number, lng0: number): number[][] {
  const phi = (lat0 * Math.PI) / 180;
  const lam = (lng0 * Math.PI) / 180;
  const east = [-Math.sin(lam), Math.cos(lam), 0];
  const north = [
    -Math.sin(phi) * Math.cos(lam),
    -Math.sin(phi) * Math.sin(lam),
    Math.cos(phi),
  ];
  const up = [
    Math.cos(phi) * Math.cos(lam),
    Math.cos(phi) * Math.sin(lam),
    Math.sin(phi),
  ];
  const o = latLngAltToEcef(lat0, lng0, 0);
  return [
    [east[0], north[0], up[0], o[0]],
    [east[1], north[1], up[1], o[1]],
    [east[2], north[2], up[2], o[2]],
    [0, 0, 0, 1],
  ];
}

describe("glbGroundPlacement", () => {
  const inv = invertMatrix4(enuTrs(45.5, -122.6)) as number[][];

  it("puts the anchor at the frame origin and leaves a north heading unrotated", () => {
    const p = glbGroundPlacement(inv, {
      lat: 45.5,
      lng: -122.6,
      heading_deg: 0,
    });
    expect(p.x).toBeCloseTo(0, 3);
    expect(p.y).toBeCloseTo(0, 3);
    expect(p.rotationZ).toBeCloseTo(0, 4);
  });

  it("turns a clockwise heading into a clockwise (negative) rotation", () => {
    const east = glbGroundPlacement(inv, {
      lat: 45.5,
      lng: -122.6,
      heading_deg: 90,
    });
    expect(east.rotationZ).toBeCloseTo(-Math.PI / 2, 4);
  });

  it("places an anchor north-east of the origin at positive x and y", () => {
    const p = glbGroundPlacement(inv, {
      lat: 45.501,
      lng: -122.599,
      heading_deg: 0,
    });
    expect(p.x).toBeGreaterThan(50);
    expect(p.y).toBeGreaterThan(100);
  });

  it("recovers the anchor from the ground position and rotation it produced", () => {
    const trs = enuTrs(45.5, -122.6);
    const anchor = { lat: 45.5012, lng: -122.5987, heading_deg: 137.5 };
    const p = glbGroundPlacement(inv, anchor);
    const back = glbAnchorFromGround(trs, p.x, p.y, p.rotationZ);
    expect(back?.lat).toBeCloseTo(anchor.lat, 6);
    expect(back?.lng).toBeCloseTo(anchor.lng, 6);
    expect(back?.heading_deg).toBeCloseTo(anchor.heading_deg, 1);
  });

  it("wraps a negative rotation into a 0-360 heading", () => {
    const trs = enuTrs(45.5, -122.6);
    const back = glbAnchorFromGround(trs, 0, 0, Math.PI / 2);
    expect(back?.heading_deg).toBeCloseTo(270, 1);
  });
});
