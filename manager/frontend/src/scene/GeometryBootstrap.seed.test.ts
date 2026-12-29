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
  api: { saveSceneGeometry },
  restJson: vi.fn(),
}));

import { seedGeometryFromLoad } from "./GeometryBootstrap";
import { persistSceneGeometry } from "../lib/roiPersist";
import {
  getRoiList,
  getTripwireList,
  resetGeometryModel,
} from "./map/geometryModel";

const UUID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee";

beforeEach(() => {
  resetGeometryModel();
  saveSceneGeometry.mockClear();
});

describe("GeometryBootstrap tripwire type on load", () => {
  it("keeps a loaded tripwire type through the next geometry save", async () => {
    seedGeometryFromLoad(
      "scene-1",
      [],
      [
        {
          uuid: UUID,
          title: "Gate",
          type: "Door",
          points: [
            [0, 0],
            [4, 4],
          ],
        },
      ],
    );

    expect(getTripwireList()[0].tripwire_type).toBe("Door");

    await persistSceneGeometry("token", "scene-1");

    const payload = saveSceneGeometry.mock.calls[0][2] as {
      tripwires: { uuid: string; type: string }[];
    };
    expect(payload.tripwires[0]).toMatchObject({ uuid: UUID, type: "Door" });
  });
});

describe("GeometryBootstrap region type on load", () => {
  it("keeps a loaded region type through the next geometry save", async () => {
    seedGeometryFromLoad(
      "scene-1",
      [
        {
          uuid: UUID,
          title: "Checkout Lane",
          type: "Checkout",
          points: [
            [0, 0],
            [4, 0],
            [4, 4],
          ],
          sectors: { thresholds: [], range_max: 10 },
        },
      ],
      [],
    );

    expect(getRoiList()[0].roi_type).toBe("Checkout");

    await persistSceneGeometry("token", "scene-1");

    const payload = saveSceneGeometry.mock.calls[0][2] as {
      rois: { uuid: string; type: string }[];
    };
    expect(payload.rois).toHaveLength(1);
    expect(payload.rois[0]).toMatchObject({ uuid: UUID, type: "Checkout" });
  });

  it("leaves an untyped loaded region blank rather than inventing a type", () => {
    seedGeometryFromLoad(
      "scene-1",
      [
        {
          uuid: UUID,
          title: "Plain",
          points: [
            [0, 0],
            [4, 0],
            [4, 4],
          ],
        },
      ],
      [],
    );

    expect(getRoiList()[0].roi_type).toBe("");
  });
});
