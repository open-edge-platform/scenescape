// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { beforeEach, describe, expect, it, vi } from "vitest";

// geometryModel touches document/window; the repo's vitest runs in node.
const dispatchSpy = vi.fn();
vi.stubGlobal("document", { getElementById: () => null });
vi.stubGlobal("window", { dispatchEvent: dispatchSpy });

import {
  resetGeometryModel,
  upsertRoiMeta,
  upsertTripMeta,
} from "../scene/map/geometryModel";
import {
  bboxOf,
  centroidOf,
  restoreGeometry,
  seedEntitiesFromGeometry,
  snapshotGeometry,
  writeRegionToModel,
  writeTripwireToModel,
} from "./geometrySync";
import type { RegionEntity, TripwireEntity } from "./types";
import {
  tripwireGroupColor,
  UNGROUPED_TRIPWIRE_COLOR,
} from "./tripwireTypeGroups";

beforeEach(() => {
  resetGeometryModel();
  dispatchSpy.mockClear();
});

describe("bboxOf / centroidOf", () => {
  it("computes bounds and centroid", () => {
    const pts: [number, number][] = [
      [0, 0],
      [4, 0],
      [4, 3],
    ];
    expect(bboxOf(pts)).toEqual({ min: [0, 0], max: [4, 3] });
    const [cx, cy] = centroidOf(pts);
    expect(cx).toBeCloseTo(8 / 3);
    expect(cy).toBeCloseTo(1);
  });

  it("handles empty input", () => {
    expect(bboxOf([])).toEqual({ min: [0, 0], max: [0, 0] });
    expect(centroidOf([])).toEqual([0, 0]);
  });
});

describe("seedEntitiesFromGeometry", () => {
  it("maps roi rows to region entities", () => {
    upsertRoiMeta("uuid-1", {
      title: "Dock",
      points: [
        [0, 0],
        [4, 0],
        [4, 3],
      ],
      volumetric: true,
      height: 2.5,
      buffer_size: 1,
    });
    upsertTripMeta("trip-1", {
      title: "Gate",
      points: [
        [1, 1],
        [5, 5],
      ],
    });
    const { regions, tripwires } = seedEntitiesFromGeometry();
    expect(regions).toHaveLength(1);
    expect(regions[0]).toMatchObject({
      id: "uuid-1",
      type: "region",
      name: "Dock",
      min: [0, 0],
      max: [4, 3],
      height: 2.5,
      volumetric: true,
      bufferSize: 1,
    });
    expect(tripwires).toHaveLength(1);
    expect(tripwires[0]).toMatchObject({
      id: "trip-1",
      type: "tripwire",
      name: "Gate",
      a: [1, 1],
      b: [5, 5],
    });
  });
});

describe("writeRegionToModel", () => {
  it("writes points to the model and publishes dirty", () => {
    const entity: RegionEntity = {
      id: "uuid-9",
      type: "region",
      name: "Yard",
      visible: true,
      points: [
        [2, 2],
        [6, 2],
        [6, 6],
      ],
      min: [2, 2],
      max: [6, 6],
      height: 1,
      color: "#30d158",
      volumetric: false,
      bufferSize: 0,
      roiType: "",
      osmDerived: false,
      occupancy: { greenMin: 0, yellowMin: 2, redMin: 5, rangeMax: 10 },
    };
    writeRegionToModel(entity);
    const snap = snapshotGeometry();
    expect(snap.rois).toHaveLength(1);
    expect(snap.rois[0].points).toEqual([
      [2, 2],
      [6, 2],
      [6, 6],
    ]);
    expect(dispatchSpy).toHaveBeenCalledWith(
      expect.objectContaining({ type: "ss-roi-dirty" }),
    );
  });
});

describe("tripwire type and OSM flag round trip", () => {
  it("seeds the type and OSM flag, and restores them after undo", () => {
    upsertTripMeta("trip-2", {
      title: "Lane",
      tripwire_type: "Vehicle",
      osm_derived: true,
      points: [
        [0, 0],
        [3, 0],
      ],
    });
    const { tripwires } = seedEntitiesFromGeometry();
    expect(tripwires[0]).toMatchObject({
      id: "trip-2",
      tripwireType: "Vehicle",
      osmDerived: true,
    });
    const snap = snapshotGeometry();
    resetGeometryModel();
    restoreGeometry(snap);
    expect(snapshotGeometry().trips[0]).toMatchObject({
      uuid: "trip-2",
      tripwire_type: "Vehicle",
      osm_derived: true,
    });
  });

  it("writes the entity type and OSM flag to the model", () => {
    const entity: TripwireEntity = {
      id: "trip-3",
      type: "tripwire",
      name: "Gate",
      visible: true,
      points: [
        [1, 1],
        [5, 5],
      ],
      a: [1, 1],
      b: [5, 5],
      color: "#ff9f0a",
      tripwireType: "Door",
      osmDerived: false,
    };
    writeTripwireToModel(entity);
    expect(snapshotGeometry().trips).toEqual([
      {
        uuid: "trip-3",
        title: "Gate",
        points: [
          [1, 1],
          [5, 5],
        ],
        tripwire_type: "Door",
        osm_derived: false,
      },
    ]);
  });
});

describe("region roi_type, OSM flag, and occupancy round trip", () => {
  it("seeds the fields from the geometry model and writes them back", () => {
    upsertRoiMeta("uuid-2", {
      title: "Queue",
      points: [
        [0, 0],
        [4, 0],
        [4, 3],
      ],
      roi_type: "Checkout",
      osm_derived: true,
      range_max: 20,
      sectors: [
        { color: "green", color_min: 0 },
        { color: "yellow", color_min: 4 },
        { color: "red", color_min: 8 },
      ],
    });
    const [region] = seedEntitiesFromGeometry().regions;
    expect(region).toMatchObject({
      roiType: "Checkout",
      osmDerived: true,
      color: "#30d158",
      occupancy: { greenMin: 0, yellowMin: 4, redMin: 8, rangeMax: 20 },
    });

    writeRegionToModel(region);
    const [roi] = snapshotGeometry().rois;
    expect(roi.roi_type).toBe("Checkout");
    expect(roi.osm_derived).toBe(true);
    expect(roi.range_max).toBe(20);
    expect(roi.sectors).toEqual([
      { color: "green", color_min: 0 },
      { color: "yellow", color_min: 4 },
      { color: "red", color_min: 8 },
    ]);
  });

  it("keeps a manually created region typed 'other' through save and reload", () => {
    const drawn: RegionEntity = {
      id: "uuid-4",
      type: "region",
      name: "Region 1",
      visible: true,
      points: [
        [0, 0],
        [2, 0],
        [2, 2],
      ],
      min: [0, 0],
      max: [2, 2],
      height: 1,
      color: "#30d158",
      volumetric: false,
      bufferSize: 0,
      roiType: "other",
      osmDerived: false,
      occupancy: { greenMin: 0, yellowMin: 2, redMin: 5, rangeMax: 10 },
    };
    writeRegionToModel(drawn);
    const [roi] = snapshotGeometry().rois;
    expect(roi.roi_type).toBe("other");
    expect(roi.osm_derived).toBe(false);

    const [reloaded] = seedEntitiesFromGeometry().regions;
    expect(reloaded.roiType).toBe("other");
  });

  it("falls back to defaults when a region has no sectors yet", () => {
    upsertRoiMeta("uuid-3", {
      title: "Bare",
      points: [
        [0, 0],
        [1, 0],
        [1, 1],
      ],
    });
    const [region] = seedEntitiesFromGeometry().regions;
    expect(region.roiType).toBe("");
    expect(region.osmDerived).toBe(false);
    expect(region.occupancy).toEqual({
      greenMin: 0,
      yellowMin: 2,
      redMin: 5,
      rangeMax: 10,
    });
  });
});

describe("tripwire seed color", () => {
  it("colors a typed tripwire by its type and a blank one with the default color", () => {
    upsertTripMeta("trip-c1", {
      title: "Lane",
      tripwire_type: "Vehicle",
      points: [
        [0, 0],
        [3, 0],
      ],
    });
    upsertTripMeta("trip-c2", {
      title: "Plain",
      tripwire_type: "",
      points: [
        [0, 0],
        [3, 0],
      ],
    });
    const { tripwires } = seedEntitiesFromGeometry();
    const byId = Object.fromEntries(tripwires.map((t) => [t.id, t]));
    expect(byId["trip-c1"].color).toBe(tripwireGroupColor("Vehicle"));
    expect(byId["trip-c1"].color).not.toBe(UNGROUPED_TRIPWIRE_COLOR);
    expect(byId["trip-c2"].color).toBe(UNGROUPED_TRIPWIRE_COLOR);
  });
});
