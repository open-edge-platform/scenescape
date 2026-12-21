// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.stubGlobal("document", { getElementById: () => null });
vi.stubGlobal("window", { dispatchEvent: vi.fn() });

import {
  entityPersistKey,
  persistGlbEntity,
  persistTripwireEntity,
  remapGeometryEntityIds,
  saveAllDirtyEntities,
  setTripwireHiddenPredicate,
} from "./entityPersist";
import { glbApi, type GlbLayer } from "./glbApi";
import { getPersistState, usePersistStore } from "../viewport/persistStore";
import { getViewportState, useViewportStore } from "../viewport/store";
import {
  glbEntityId,
  type GlbLayerEntity,
  type RegionEntity,
  type TripwireEntity,
} from "../viewport/types";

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
      tripwireType: "",
      osmDerived: false,
    };
    expect(entityPersistKey({ ...t, color: "#000000" })).toBe(
      entityPersistKey(t),
    );
  });

  it("changes when the tripwire type changes", () => {
    const t: TripwireEntity = {
      id: "t2",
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
      tripwireType: "",
      osmDerived: false,
    };
    expect(entityPersistKey({ ...t, tripwireType: "Vehicle" })).not.toBe(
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

function glbEntity(): GlbLayerEntity {
  return {
    id: glbEntityId("L1"),
    type: "glb",
    name: "Hall",
    visible: true,
    layerId: "L1",
    order: 0,
    placed: false,
    anchor: { lat: 1, lng: 2, heading_deg: 3 },
    footprint: { width: 10, height: 10 },
    downloadUrl: "/media/L1.glb",
  };
}

function serverLayer(patch: Partial<GlbLayer> = {}): GlbLayer {
  return {
    id: "L1",
    order: 0,
    enabled: true,
    name: "Hall",
    filename: "L1.glb",
    download_url: "/media/L1.glb",
    anchor: { lat: 1.5, lng: 2.5, heading_deg: 4 },
    footprint_m: { width: 12, height: 8 },
    preview_url: null,
    ...patch,
  };
}

describe("persistGlbEntity", () => {
  it("takes the placed state and footprint from the server response", async () => {
    const entity = glbEntity();
    getViewportState().upsertEntities([entity]);
    vi.spyOn(glbApi, "updateLayer").mockResolvedValue(serverLayer());

    await persistGlbEntity("tok", "s1", entity);

    const stored = getViewportState().entities[entity.id] as GlbLayerEntity;
    expect(stored.placed).toBe(true);
    expect(stored.anchor).toEqual({ lat: 1.5, lng: 2.5, heading_deg: 4 });
    expect(stored.footprint).toEqual({ width: 12, height: 8 });
  });
});

const isTripwireHidden = (uuid: string) =>
  getViewportState().entities[uuid]?.visible === false;

describe("saveAllDirtyEntities", () => {
  it("reports the server message of a refused layer save, not a generic one", async () => {
    getViewportState().upsertEntities([glbEntity()]);
    vi.spyOn(glbApi, "updateLayer").mockRejectedValue({
      status: 409,
      message: "Placed GLB layers total 600 MB, over the limit",
    });

    const result = await saveAllDirtyEntities({
      authToken: "tok",
      sceneId: "s1",
      cameras: [],
      sensors: [],
    });

    expect(result.saved).toBe(0);
    expect(result.errors).toEqual([
      "Hall: Placed GLB layers total 600 MB, over the limit",
    ]);
  });
});

function tripEntity(
  id: string,
  patch: Partial<TripwireEntity> = {},
): TripwireEntity {
  return {
    id,
    type: "tripwire",
    name: id,
    visible: true,
    points: [
      [0, 0],
      [1, 1],
    ],
    a: [0, 0],
    b: [1, 1],
    color: "#ff9f0a",
    tripwireType: "",
    osmDerived: false,
    ...patch,
  };
}

describe("hidden unsaved OSM tripwire suggestions", () => {
  beforeEach(() => {
    setTripwireHiddenPredicate(isTripwireHidden);
  });

  afterEach(() => {
    setTripwireHiddenPredicate(() => false);
    delete window.ssPersistGeometry;
  });

  it("stays dirty after a bulk save while other suggestions are saved", async () => {
    window.ssPersistGeometry = vi.fn(async () => ({ roiIds: {}, tripIds: {} }));
    getViewportState().upsertEntities([
      tripEntity("osm-hidden", { osmDerived: true, visible: false }),
      tripEntity("osm-shown", { osmDerived: true }),
    ]);

    const result = await saveAllDirtyEntities({
      authToken: "tok",
      sceneId: "s1",
      cameras: [],
      sensors: [],
    });

    expect(result.saved).toBe(1);
    expect(getPersistState().baselines["osm-hidden"]).toBeUndefined();
    expect(getPersistState().baselines["osm-shown"]).toBeDefined();
  });

  it("stays dirty when saved on its own", async () => {
    window.ssPersistGeometry = vi.fn(async () => ({ roiIds: {}, tripIds: {} }));
    const hidden = tripEntity("osm-solo", { osmDerived: true, visible: false });
    getViewportState().upsertEntities([hidden]);

    await persistTripwireEntity(hidden);

    expect(getPersistState().baselines["osm-solo"]).toBeUndefined();
  });
});
