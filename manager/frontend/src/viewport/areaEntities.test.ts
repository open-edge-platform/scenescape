// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import { latLngAltToEcef } from "../lib/geoCoords";
import type { GeoBounds } from "../lib/geoCoords";
import { entityIdsInArea } from "./areaEntities";
import type { ViewportEntity } from "./types";

const LAT0 = 45;
const LNG0 = 7;

/** Local ENU frame anchored at (LAT0, LNG0): local x = east, y = north. */
function enuTrs(): number[][] {
  const phi = (LAT0 * Math.PI) / 180;
  const lam = (LNG0 * Math.PI) / 180;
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
  const origin = latLngAltToEcef(LAT0, LNG0, 0);
  return [
    [east[0], north[0], up[0], origin[0]],
    [east[1], north[1], up[1], origin[1]],
    [east[2], north[2], up[2], origin[2]],
    [0, 0, 0, 1],
  ];
}

/** About 0.001 degrees around the anchor (roughly 100 m). */
const BOX: GeoBounds = {
  south: LAT0 - 0.001,
  north: LAT0 + 0.001,
  west: LNG0 - 0.001,
  east: LNG0 + 0.001,
};

function region(id: string, points: [number, number][]): ViewportEntity {
  return { id, type: "region", points } as unknown as ViewportEntity;
}

function tripwire(id: string, points: [number, number][]): ViewportEntity {
  return { id, type: "tripwire", points } as unknown as ViewportEntity;
}

describe("entityIdsInArea", () => {
  const trs = enuTrs();

  it("selects regions and tripwires with a vertex inside the box", () => {
    const entities = {
      "reg-in": region("reg-in", [
        [0, 0],
        [5000, 0],
      ]),
      "tw-in": tripwire("tw-in", [[20, 20]]),
      "reg-out": region("reg-out", [
        [5000, 0],
        [5000, 5000],
      ]),
      "tw-out": tripwire("tw-out", [[-5000, -5000]]),
    };
    expect(entityIdsInArea(entities, trs, BOX).sort()).toEqual([
      "reg-in",
      "tw-in",
    ]);
  });

  it("ignores non-region and non-tripwire entities", () => {
    const entities = {
      cam: { id: "cam", type: "camera", points: [[0, 0]] } as unknown as ViewportEntity,
    };
    expect(entityIdsInArea(entities, trs, BOX)).toEqual([]);
  });

  it("returns an empty list when nothing is inside", () => {
    const entities = {
      "reg-far": region("reg-far", [[10000, 10000]]),
    };
    expect(entityIdsInArea(entities, trs, BOX)).toEqual([]);
  });

  it("skips entities without points", () => {
    const entities = { "reg-empty": region("reg-empty", []) };
    expect(entityIdsInArea(entities, trs, BOX)).toEqual([]);
  });
});
