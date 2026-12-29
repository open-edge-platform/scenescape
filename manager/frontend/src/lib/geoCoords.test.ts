// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import {
  MAX_OSM_BBOX_SPAN_DEG,
  boundsOfLocalPoints,
  boxCornersLocal,
  invertMatrix4,
  isOsmBboxTooLarge,
  latLngAltToEcef,
  latLngToLocal,
  localToLatLng,
  parseTrsMatrix,
} from "./geoCoords";

/**
 * ENU-aligned local frame anchored at (lat0, lng0): local +X = east,
 * +Y = north, +Z = up, scale 1. Equivalent in shape to a scene trs_matrix.
 */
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
  const origin = latLngAltToEcef(lat0, lng0, 0);
  const cols = [east, north, up];
  return [
    [cols[0][0], cols[1][0], cols[2][0], origin[0]],
    [cols[0][1], cols[1][1], cols[2][1], origin[1]],
    [cols[0][2], cols[1][2], cols[2][2], origin[2]],
    [0, 0, 0, 1],
  ];
}

describe("parseTrsMatrix", () => {
  it("accepts a finite 4x4 matrix", () => {
    const trs = enuTrs(45, -122);
    expect(parseTrsMatrix(trs)).toEqual(trs);
  });

  it("rejects missing, malformed, or non-finite payloads", () => {
    expect(parseTrsMatrix(null)).toBeNull();
    expect(parseTrsMatrix([[1, 0, 0, 0]])).toBeNull();
    expect(
      parseTrsMatrix(Array.from({ length: 4 }, () => [1, 2, 3])),
    ).toBeNull();
    expect(
      parseTrsMatrix([
        [1, 0, 0, Number.NaN],
        [0, 1, 0, 0],
        [0, 0, 1, 0],
        [0, 0, 0, 1],
      ]),
    ).toBeNull();
  });
});

describe("invertMatrix4", () => {
  it("returns the inverse of a geo trs", () => {
    const trs = enuTrs(45, -122);
    const inv = invertMatrix4(trs);
    expect(inv).not.toBeNull();
    const product = trs.map((row) =>
      [0, 1, 2, 3].map((j) =>
        row.reduce((acc, v, k) => acc + v * (inv as number[][])[k][j], 0),
      ),
    );
    for (let i = 0; i < 4; i++) {
      for (let j = 0; j < 4; j++) {
        expect(product[i][j]).toBeCloseTo(i === j ? 1 : 0, 6);
      }
    }
  });

  it("returns null for a singular matrix", () => {
    const singular = [
      [1, 0, 0, 0],
      [1, 0, 0, 0],
      [0, 0, 1, 0],
      [0, 0, 0, 1],
    ];
    expect(invertMatrix4(singular)).toBeNull();
  });
});

describe("local <-> lon/lat", () => {
  const lat0 = 45.5;
  const lng0 = -122.6;
  const trs = enuTrs(lat0, lng0);
  const trsInv = invertMatrix4(trs) as number[][];

  it("round-trips a local ground point", () => {
    const { lat, lng } = localToLatLng(trs, 120, -340, 0);
    const [x, y, z] = latLngToLocal(trsInv, lat, lng, 0);
    expect(x).toBeCloseTo(120, 4);
    expect(y).toBeCloseTo(-340, 4);
    // The local frame is a tangent plane; a point ~370 m from the origin sits
    // about 1 cm above the ellipsoid, and localToLatLng drops altitude.
    expect(Math.abs(z)).toBeLessThan(0.05);
  });

  it("maps north and east offsets to the expected lat/lng direction", () => {
    const north = localToLatLng(trs, 0, 1000);
    const east = localToLatLng(trs, 1000, 0);
    expect(north.lat).toBeGreaterThan(lat0);
    expect(east.lng).toBeGreaterThan(lng0);
    // ~1 km north is roughly 1/111 degree of latitude.
    expect(north.lat - lat0).toBeCloseTo(1000 / 111000, 3);
  });

  it("builds a box outline that round-trips to the same bounds", () => {
    const pts: [number, number][] = [
      [-50, -20],
      [80, 60],
    ];
    const b = boundsOfLocalPoints(trs, pts);
    expect(b.south).toBeLessThan(b.north);
    expect(b.west).toBeLessThan(b.east);
    const corners = boxCornersLocal(trsInv, b);
    expect(corners).toHaveLength(4);
    const back = boundsOfLocalPoints(trs, corners);
    expect(back.south).toBeCloseTo(b.south, 9);
    expect(back.north).toBeCloseTo(b.north, 9);
    expect(back.west).toBeCloseTo(b.west, 9);
    expect(back.east).toBeCloseTo(b.east, 9);
  });
});

describe("isOsmBboxTooLarge", () => {
  it("allows spans up to the backend limit", () => {
    expect(
      isOsmBboxTooLarge({
        south: 45,
        west: -122,
        north: 45 + MAX_OSM_BBOX_SPAN_DEG,
        east: -122 + MAX_OSM_BBOX_SPAN_DEG,
      }),
    ).toBe(false);
  });

  it("flags a span beyond the limit on either axis", () => {
    expect(
      isOsmBboxTooLarge({ south: 45, west: -122, north: 45.06, east: -121.99 }),
    ).toBe(true);
    expect(
      isOsmBboxTooLarge({ south: 45, west: -122, north: 45.01, east: -121.9 }),
    ).toBe(true);
  });
});
