// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { beforeEach, describe, expect, it, vi } from "vitest";

vi.stubGlobal("document", { getElementById: () => null });
vi.stubGlobal("window", { dispatchEvent: vi.fn() });

const { saveSceneGeometry, saveSceneRegion } = vi.hoisted(() => ({
  saveSceneGeometry: vi.fn(
    async (..._args: unknown[]) => ({ roi_ids: {}, trip_ids: {} }),
  ),
  saveSceneRegion: vi.fn(
    async (..._args: unknown[]) => ({ roi_ids: {} as Record<string, string> }),
  ),
}));

vi.mock("./rest", () => ({
  api: { saveSceneGeometry, saveSceneRegion },
  restJson: vi.fn(),
}));

import { persistSceneGeometry } from "./roiPersist";
import {
  getRoiList,
  resetGeometryModel,
  upsertRoiMeta,
} from "../scene/map/geometryModel";
import { resetRoiGroups } from "../scene/editors/roiGroups";

const DOCK = "11111111-2222-4333-8444-555555555555";
const YARD = "66666666-7777-4888-8999-aaaaaaaaaaaa";
const SQUARE: [number, number][] = [
  [0, 0],
  [10, 0],
  [10, 10],
];

beforeEach(() => {
  resetGeometryModel();
  resetRoiGroups();
  saveSceneGeometry.mockClear();
  saveSceneRegion.mockClear();
  upsertRoiMeta(DOCK, { title: "Dock", points: SQUARE });
  upsertRoiMeta(YARD, { title: "Yard", points: SQUARE });
});

describe("single-region save", () => {
  it("saves only the requested region and never the batch endpoint", async () => {
    await persistSceneGeometry("token", "scene-1", { onlyRegionId: DOCK });

    expect(saveSceneGeometry).not.toHaveBeenCalled();
    expect(saveSceneRegion).toHaveBeenCalledTimes(1);
    const [, sceneId, payload] = saveSceneRegion.mock.calls[0] as [
      string,
      string,
      { uuid: string; title: string },
    ];
    expect(sceneId).toBe("scene-1");
    expect(payload).toMatchObject({ uuid: DOCK, title: "Dock" });
  });

  it("leaves the other staged regions in the model untouched", async () => {
    await persistSceneGeometry("token", "scene-1", { onlyRegionId: DOCK });

    const yard = getRoiList().find((r) => r.uuid === YARD);
    expect(yard?.title).toBe("Yard");
    expect(getRoiList()).toHaveLength(2);
  });

  it("returns an empty id map when the region is not in the model", async () => {
    const result = await persistSceneGeometry("token", "scene-1", {
      onlyRegionId: "00000000-0000-4000-8000-000000000000",
    });

    expect(saveSceneRegion).not.toHaveBeenCalled();
    expect(result).toEqual({ roiIds: {}, tripIds: {} });
  });
});
