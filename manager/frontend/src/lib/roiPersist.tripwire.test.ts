// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { beforeEach, describe, expect, it, vi } from "vitest";

vi.stubGlobal("document", { getElementById: () => null });
vi.stubGlobal("window", { dispatchEvent: vi.fn() });

const { saveSceneGeometry } = vi.hoisted(() => ({
  saveSceneGeometry: vi.fn(
    async (..._args: unknown[]) => ({ roi_ids: {}, trip_ids: {} }),
  ),
}));

vi.mock("./rest", () => ({
  api: { saveSceneGeometry, saveSceneRegion: vi.fn() },
  restJson: vi.fn(),
}));

import { persistSceneGeometry } from "./roiPersist";
import {
  getTripwireList,
  resetGeometryModel,
  upsertTripMeta,
} from "../scene/map/geometryModel";
import { resetRoiGroups } from "../scene/editors/roiGroups";

const GATE = "77777777-8888-4999-8aaa-bbbbbbbbbbbb";
const LINE: [number, number][] = [
  [0, 0],
  [5, 5],
];

beforeEach(() => {
  resetGeometryModel();
  resetRoiGroups();
  saveSceneGeometry.mockClear();
});

describe("tripwire batch save", () => {
  it("sends the tripwire type in the batch payload", async () => {
    upsertTripMeta(GATE, { title: "Gate", tripwire_type: "Door", points: LINE });

    await persistSceneGeometry("token", "scene-1");

    const payload = saveSceneGeometry.mock.calls[0][2] as {
      tripwires: { uuid: string; type?: string }[];
    };
    expect(payload.tripwires).toHaveLength(1);
    expect(payload.tripwires[0]).toMatchObject({ uuid: GATE, type: "Door" });
  });

  it("clears the OSM-derived flag on tripwires after a successful save", async () => {
    upsertTripMeta(GATE, {
      title: "Gate",
      tripwire_type: "Door",
      osm_derived: true,
      points: LINE,
    });

    await persistSceneGeometry("token", "scene-1");

    expect(getTripwireList()[0].osm_derived).toBeFalsy();
  });

  it.each([
    { osm: true, hidden: true, sent: false },
    { osm: true, hidden: false, sent: true },
    { osm: false, hidden: true, sent: true },
    { osm: false, hidden: false, sent: true },
  ])(
    "saves a tripwire unless it is an unsaved hidden OSM suggestion (osm=$osm, hidden=$hidden)",
    async ({ osm, hidden, sent }) => {
      upsertTripMeta(GATE, {
        title: "Gate",
        tripwire_type: "Door",
        osm_derived: osm,
        points: LINE,
      });

      await persistSceneGeometry(
        "token",
        "scene-1",
        undefined,
        () => hidden,
      );

      const payload = saveSceneGeometry.mock.calls[0][2] as {
        tripwires: { uuid: string }[];
      };
      expect(payload.tripwires.map((t) => t.uuid)).toEqual(sent ? [GATE] : []);
      expect(getTripwireList()[0].osm_derived).toBe(osm && hidden);
    },
  );
});
