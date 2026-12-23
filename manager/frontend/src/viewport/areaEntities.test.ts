// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import { latLngAltToEcef } from "../lib/geoCoords";
import type { GeoBounds } from "../lib/geoCoords";
import {
  areaFromDrag,
  entityIdsInArea,
  entityIdsInLocalArea,
  entityIdsInSelection,
} from "./areaEntities";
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
      cam: {
        id: "cam",
        type: "camera",
        points: [[0, 0]],
      } as unknown as ViewportEntity,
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

  it("selects GLB layers whose anchor is inside the box", () => {
    const glb = (id: string, lat: number, lng: number) =>
      ({
        id,
        type: "glb",
        anchor: { lat, lng, heading_deg: 0 },
      }) as unknown as ViewportEntity;
    const entities = {
      "glb-in": glb("glb-in", LAT0, LNG0),
      "glb-out": glb("glb-out", LAT0 + 1, LNG0),
    };
    expect(entityIdsInArea(entities, trs, BOX)).toEqual(["glb-in"]);
  });
});

describe("entityIdsInLocalArea", () => {
  it("selects regions and tripwires with a vertex inside the meters box", () => {
    const entities = {
      "reg-in": region("reg-in", [
        [1, 1],
        [50, 50],
      ]),
      "tw-edge": tripwire("tw-edge", [[10, 10]]),
      "reg-out": region("reg-out", [[11, 11]]),
    };
    expect(entityIdsInLocalArea(entities, [0, 0], [10, 10]).sort()).toEqual([
      "reg-in",
      "tw-edge",
    ]);
  });
});

describe("entityIdsInSelection", () => {
  const trs = enuTrs();
  const entities = { "reg-in": region("reg-in", [[0, 0]]) };

  it("dispatches on the area kind", () => {
    expect(
      entityIdsInSelection(
        entities,
        { kind: "geo", bounds: BOX, min: [-1, -1], max: [1, 1] },
        trs,
      ),
    ).toEqual(["reg-in"]);
    expect(
      entityIdsInSelection(
        entities,
        { kind: "local", min: [-1, -1], max: [1, 1] },
        null,
      ),
    ).toEqual(["reg-in"]);
  });

  it("selects nothing for a geo area without a transform", () => {
    expect(
      entityIdsInSelection(
        entities,
        { kind: "geo", bounds: BOX, min: [-1, -1], max: [1, 1] },
        null,
      ),
    ).toEqual([]);
  });
});

describe("areaFromDrag", () => {
  it("builds a meters box in any drag direction without a transform", () => {
    expect(areaFromDrag(null, [5, -2], [1, 4])).toEqual({
      kind: "local",
      min: [1, -2],
      max: [5, 4],
    });
  });

  it("builds a lon/lat box with a transform", () => {
    const area = areaFromDrag(enuTrs(), [-50, -50], [50, 50]);
    expect(area.kind).toBe("geo");
    if (area.kind === "geo") {
      expect(area.bounds.south).toBeLessThan(LAT0);
      expect(area.bounds.north).toBeGreaterThan(LAT0);
    }
  });
});
