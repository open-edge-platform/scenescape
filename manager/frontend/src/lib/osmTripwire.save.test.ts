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

vi.mock("./rest", () => ({
  api: { saveSceneGeometry },
  restJson: vi.fn(),
}));

import { addOsmTripwirePreviews } from "./osmTripwire";
import { persistSceneGeometry } from "./roiPersist";
import {
  getTripwireList,
  resetGeometryModel,
} from "../scene/map/geometryModel";
import { resetRoiGroups } from "../scene/editors/roiGroups";

const UUID = "66666666-7777-4888-8999-aaaaaaaaaaaa";

beforeEach(() => {
  resetGeometryModel();
  resetRoiGroups();
  saveSceneGeometry.mockClear();
});

describe("OSM tripwire suggestions in the geometry save", () => {
  it("sends unsaved OSM tripwires with type and ordered points, then clears the flag", async () => {
    addOsmTripwirePreviews({
      tripwires: [
        {
          uuid: UUID,
          name: "Main St / Sidewalk",
          type: "Road -> Pedestrian",
          group: "Road -> Pedestrian",
          points: [
            [0, 0],
            [5, 0],
            [5, 5],
          ],
        },
      ],
    });

    await persistSceneGeometry("token", "scene-1");

    const payload = saveSceneGeometry.mock.calls[0][2] as {
      tripwires: {
        uuid: string;
        title: string;
        type: string;
        points: number[][];
      }[];
    };
    expect(payload.tripwires).toHaveLength(1);
    expect(payload.tripwires[0]).toMatchObject({
      uuid: UUID,
      title: "Main St / Sidewalk",
      type: "Road -> Pedestrian",
    });
    expect(payload.tripwires[0].points).toEqual([
      [0, 0],
      [5, 0],
      [5, 5],
    ]);
    expect(
      getTripwireList().find((t) => t.uuid === UUID)?.osm_derived,
    ).toBeFalsy();
  });
});
