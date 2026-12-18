// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { beforeEach, describe, expect, it, vi } from "vitest";

vi.stubGlobal("document", { getElementById: () => null });
vi.stubGlobal("window", { dispatchEvent: vi.fn() });

const { saveSceneGeometry } = vi.hoisted(() => ({
  saveSceneGeometry: vi.fn(async (..._args: unknown[]) => ({
    roi_ids: {},
    trip_ids: {},
  })),
}));

vi.mock("../lib/rest", () => ({
  api: { saveSceneGeometry, saveSceneRegion: vi.fn() },
  restJson: vi.fn(),
}));

import { persistSceneGeometry } from "../lib/roiPersist";
import {
  getTripwireList,
  resetGeometryModel,
  upsertTripMeta,
} from "../scene/map/geometryModel";
import { resetRoiGroups } from "../scene/editors/roiGroups";
import { seedEntitiesFromGeometry, writeTripwireToModel } from "./geometrySync";
import type { TripwireEntity } from "./types";
import {
  tripwireGroupColor,
  UNGROUPED_TRIPWIRE_COLOR,
} from "./tripwireTypeGroups";

const GATE = "77777777-8888-4999-8aaa-bbbbbbbbbbbb";
const LINE: [number, number][] = [
  [0, 0],
  [5, 5],
];

function seededTripwire(): TripwireEntity {
  const [entity] = seedEntitiesFromGeometry().tripwires;
  return entity;
}

beforeEach(() => {
  resetGeometryModel();
  resetRoiGroups();
  saveSceneGeometry.mockClear();
});

describe("tripwire type round trip", () => {
  it("saves an edited type and reseeds the new type and color", async () => {
    upsertTripMeta(GATE, {
      title: "Gate",
      tripwire_type: "Door",
      points: LINE,
    });
    const seeded = seededTripwire();

    writeTripwireToModel({
      ...seeded,
      tripwireType: "Vehicle",
      color: tripwireGroupColor("Vehicle"),
    });
    await persistSceneGeometry("token", "scene-1");

    const payload = saveSceneGeometry.mock.calls[0][2] as {
      tripwires: { uuid: string; type?: string }[];
    };
    expect(payload.tripwires).toEqual([
      expect.objectContaining({ uuid: GATE, type: "Vehicle" }),
    ]);
    const reseeded = seededTripwire();
    expect(reseeded.tripwireType).toBe("Vehicle");
    expect(reseeded.color).toBe(tripwireGroupColor("Vehicle"));
  });

  it("saves a cleared type as blank and reseeds the ungrouped color", async () => {
    upsertTripMeta(GATE, {
      title: "Gate",
      tripwire_type: "Door",
      points: LINE,
    });
    const seeded = seededTripwire();

    writeTripwireToModel({
      ...seeded,
      tripwireType: "",
      color: UNGROUPED_TRIPWIRE_COLOR,
    });
    await persistSceneGeometry("token", "scene-1");

    const payload = saveSceneGeometry.mock.calls[0][2] as {
      tripwires: { uuid: string; type?: string }[];
    };
    expect(payload.tripwires[0]).toMatchObject({ uuid: GATE, type: "" });
    expect(seededTripwire().color).toBe(UNGROUPED_TRIPWIRE_COLOR);
  });

  it("clears the OSM-derived flag in the model after saving an edited suggestion", async () => {
    upsertTripMeta(GATE, {
      title: "Gate",
      tripwire_type: "Door",
      osm_derived: true,
      points: LINE,
    });
    const seeded = seededTripwire();
    expect(seeded.osmDerived).toBe(true);

    writeTripwireToModel({ ...seeded, tripwireType: "Vehicle" });
    await persistSceneGeometry("token", "scene-1");

    expect(getTripwireList()[0].osm_derived).toBeFalsy();
    expect(seededTripwire().osmDerived).toBe(false);
  });
});
