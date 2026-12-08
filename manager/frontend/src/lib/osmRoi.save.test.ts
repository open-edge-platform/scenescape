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
  api: { saveSceneGeometry },
  restJson: vi.fn(),
}));

import { addOsmRoiPreviews } from "./osmRoi";
import { persistSceneGeometry } from "./roiPersist";
import { getRoiList, resetGeometryModel } from "../scene/map/geometryModel";
import { resetRoiGroups } from "../scene/editors/roiGroups";

const UUID = "11111111-2222-4333-8444-555555555555";

beforeEach(() => {
  resetGeometryModel();
  resetRoiGroups();
  saveSceneGeometry.mockClear();
});

describe("OSM suggestions in the geometry save", () => {
  it("sends unsaved OSM regions in the default geometry batch", async () => {
    addOsmRoiPreviews({
      rois: [
        {
          uuid: UUID,
          name: "Main St",
          type: "road",
          points: [
            [0, 0],
            [10, 0],
            [10, 10],
          ],
        },
      ],
      bearing: 0,
      center: [0, 0],
    });

    await persistSceneGeometry("token", "scene-1");

    const payload = saveSceneGeometry.mock.calls[0][2] as {
      rois: { uuid: string; title: string; type: string }[];
    };
    expect(payload.rois).toHaveLength(1);
    expect(payload.rois[0]).toMatchObject({
      uuid: UUID,
      title: "Main St",
      type: "road",
    });
    expect(getRoiList().find((r) => r.uuid === UUID)?.osm_derived).toBe(false);
  });
});
