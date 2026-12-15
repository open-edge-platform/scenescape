// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { beforeEach, describe, expect, it, vi } from "vitest";

vi.stubGlobal("document", { getElementById: () => null });
vi.stubGlobal("window", { dispatchEvent: vi.fn() });

import { entityPersistKey, remapGeometryEntityIds } from "./entityPersist";
import { getPersistState, usePersistStore } from "../viewport/persistStore";
import { getViewportState, useViewportStore } from "../viewport/store";
import type { RegionEntity, TripwireEntity } from "../viewport/types";

function region(id: string, name = "Region"): RegionEntity {
  return {
    id,
    type: "region",
    name,
    visible: true,
    points: [
      [0, 0],
      [1, 0],
      [1, 1],
    ],
    min: [0, 0],
    max: [1, 1],
    height: 1,
    color: "#30d158",
    volumetric: false,
    bufferSize: 0,
    roiType: "",
    osmDerived: false,
    occupancy: { greenMin: 0, yellowMin: 2, redMin: 5, rangeMax: 10 },
  };
}

beforeEach(() => {
  useViewportStore.setState({
    entities: {},
    selectedId: null,
    past: [],
    future: [],
    structVersion: 0,
  });
  usePersistStore.setState({ baselines: {} });
});

describe("entityPersistKey", () => {
  it("ignores region color, which is derived from the saved sectors", () => {
    const a = region("r1", "Dock");
    expect(entityPersistKey({ ...a, color: "#ff453a" })).toBe(
      entityPersistKey(a),
    );
  });

  it("tracks region roi type and occupancy edits", () => {
    const a = region("r1", "Dock");
    const base = entityPersistKey(a);
    expect(entityPersistKey({ ...a, roiType: "Queue" })).not.toBe(base);
    expect(
      entityPersistKey({
        ...a,
        occupancy: { ...a.occupancy, redMin: 9 },
      }),
    ).not.toBe(base);
  });

  it("ignores tripwire color, which has no persisted field", () => {
    const t: TripwireEntity = {
      id: "t1",
      type: "tripwire",
      name: "Gate",
      visible: true,
      points: [
        [0, 0],
        [1, 1],
      ],
      a: [0, 0],
      b: [1, 1],
      color: "#ff9f0a",
    };
    expect(entityPersistKey({ ...t, color: "#000000" })).toBe(
      entityPersistKey(t),
    );
  });
});

describe("remapGeometryEntityIds", () => {
  it("replaces draft ids so the outliner does not keep a duplicate", () => {
    const draft = "draft-abc";
    const uid = "11111111-2222-4333-8444-555555555555";
    getViewportState().upsertEntities([region(draft, "Dock")]);
    getViewportState().select(draft);
    getPersistState().captureBaselines([draft]);

    // Simulate geometry reseed after server create (new uid already present).
    getViewportState().upsertEntities([region(uid, "Dock")]);

    remapGeometryEntityIds({ [draft]: uid });

    const after = getViewportState();
    expect(after.entities[draft]).toBeUndefined();
    expect(after.entities[uid]?.name).toBe("Dock");
    expect(after.selectedId).toBe(uid);
    expect(getPersistState().baselines[draft]).toBeUndefined();
    expect(getPersistState().baselines[uid]).toBeDefined();
  });

  it("no-ops when old and new ids match", () => {
    const uid = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee";
    getViewportState().upsertEntities([region(uid)]);
    remapGeometryEntityIds({ [uid]: uid });
    expect(getViewportState().entities[uid]).toBeDefined();
  });
});
