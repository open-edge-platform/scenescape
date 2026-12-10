// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import { normalizeChildOverlays } from "./childOverlays";

describe("normalizeChildOverlays", () => {
  it("keeps valid rois, tripwires, and sensors", () => {
    const snap = normalizeChildOverlays({
      rois: [
        {
          uuid: "r1",
          title: "Zone",
          from_child_scene: "Child",
          points: [
            [0, 0],
            [1, 0],
            [1, 1],
          ],
        },
      ],
      tripwires: [
        {
          uuid: "t1",
          title: "Line",
          points: [
            [0, 0],
            [2, 0],
          ],
        },
      ],
      sensors: [
        {
          title: "ChildSensor",
          area: "circle",
          x: 1,
          y: 1,
          radius: 0.5,
          from_child_scene: "Child",
        },
      ],
    });
    expect(snap.rois).toHaveLength(1);
    expect(snap.tripwires).toHaveLength(1);
    expect(snap.sensors[0]?.title).toBe("ChildSensor");
  });

  it("drops incomplete geometry", () => {
    const snap = normalizeChildOverlays({
      rois: [{ uuid: "r", points: [[0, 0]] }],
      tripwires: [{ uuid: "t", points: [[0, 0]] }],
      sensors: [{ title: "" }],
    });
    expect(snap.rois).toHaveLength(0);
    expect(snap.tripwires).toHaveLength(0);
    expect(snap.sensors).toHaveLength(0);
  });
});
