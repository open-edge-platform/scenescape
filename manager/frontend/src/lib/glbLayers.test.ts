// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { beforeEach, describe, expect, it, vi } from "vitest";

vi.stubGlobal("document", { getElementById: () => null });
vi.stubGlobal("window", { dispatchEvent: vi.fn() });

vi.mock("./glbApi", () => ({ glbApi: { listLayers: vi.fn() } }));

import { entityPersistKey } from "./entityPersist";
import { glbApi, type GlbLayer } from "./glbApi";
import {
  allGlbLayersPlaced,
  glbLayerToEntity,
  loadGlbLayers,
  useGlbLayerStore,
} from "./glbLayers";
import {
  isEntityPersistDirty,
  usePersistStore,
} from "../viewport/persistStore";
import { getViewportState, useViewportStore } from "../viewport/store";
import { glbEntityId, type GlbLayerEntity } from "../viewport/types";

const listLayers = vi.mocked(glbApi.listLayers);

function layer(id: string, order: number, enabled = false): GlbLayer {
  return {
    id,
    order,
    enabled,
    name: `Layer ${order + 1}`,
    filename: `${id}.glb`,
    download_url: `/media/${id}.glb`,
    anchor: { lat: 10, lng: 20, heading_deg: 0 },
    footprint_m: { width: 30, height: 20 },
    preview_url: null,
  };
}

beforeEach(() => {
  useViewportStore.setState({
    entities: {},
    selectedId: null,
    selectedIds: [],
    structVersion: 0,
  });
  usePersistStore.setState({ baselines: {} });
  useGlbLayerStore.setState({ supported: false, maxLayers: 0 });
  listLayers.mockReset();
});

describe("loadGlbLayers", () => {
  it("mirrors the layers as clean glb entities and records the limit", async () => {
    listLayers.mockResolvedValue({
      max_layers: 4,
      layers: [layer("a", 0, true), layer("b", 1)],
    });
    await loadGlbLayers("tok", "s1");

    const { entities } = getViewportState();
    const a = entities[glbEntityId("a")] as GlbLayerEntity;
    expect(a.type).toBe("glb");
    expect(a.name).toBe("Layer 1");
    expect(a.placed).toBe(true);
    expect((entities[glbEntityId("b")] as GlbLayerEntity).placed).toBe(false);
    expect(isEntityPersistDirty(glbEntityId("a"))).toBe(false);
    expect(useGlbLayerStore.getState()).toMatchObject({
      supported: true,
      maxLayers: 4,
    });
  });

  it("keeps an unsaved anchor edit across a reload but takes the server's placement", async () => {
    listLayers.mockResolvedValue({ max_layers: 4, layers: [layer("a", 0)] });
    await loadGlbLayers("tok", "s1");
    const id = glbEntityId("a");
    const edited = { lat: 11, lng: 21, heading_deg: 90 };
    getViewportState().updateEntity(id, { anchor: edited });
    expect(isEntityPersistDirty(id)).toBe(true);

    listLayers.mockResolvedValue({
      max_layers: 4,
      layers: [layer("a", 0, true)],
    });
    await loadGlbLayers("tok", "s1");

    const kept = getViewportState().entities[id] as GlbLayerEntity;
    expect(kept.anchor).toEqual(edited);
    expect(kept.placed).toBe(true);
    expect(isEntityPersistDirty(id)).toBe(true);
  });

  it("drops layers the server no longer lists", async () => {
    listLayers.mockResolvedValue({
      max_layers: 4,
      layers: [layer("a", 0), layer("b", 1)],
    });
    await loadGlbLayers("tok", "s1");
    listLayers.mockResolvedValue({ max_layers: 4, layers: [layer("b", 0)] });
    await loadGlbLayers("tok", "s1");

    const { entities } = getViewportState();
    expect(entities[glbEntityId("a")]).toBeUndefined();
    expect((entities[glbEntityId("b")] as GlbLayerEntity).order).toBe(0);
  });

  it("clears the layers and marks the scene unsupported when the request fails", async () => {
    listLayers.mockResolvedValue({ max_layers: 4, layers: [layer("a", 0)] });
    await loadGlbLayers("tok", "s1");
    listLayers.mockRejectedValue({ status: 400, message: "not geospatial" });
    await loadGlbLayers("tok", "s1");

    expect(getViewportState().entities[glbEntityId("a")]).toBeUndefined();
    expect(useGlbLayerStore.getState().supported).toBe(false);
  });
});

describe("glb entities", () => {
  it("fingerprints only the anchor", () => {
    const e = glbLayerToEntity(layer("a", 0));
    const base = entityPersistKey(e);
    expect(entityPersistKey({ ...e, placed: true, visible: false })).toBe(base);
    expect(
      entityPersistKey({ ...e, anchor: { ...e.anchor, heading_deg: 45 } }),
    ).not.toBe(base);
  });

  it("reports apply-all only when every layer is placed", () => {
    const placed = glbLayerToEntity(layer("a", 0, true));
    const off = glbLayerToEntity(layer("b", 1));
    expect(allGlbLayersPlaced([])).toBe(false);
    expect(allGlbLayersPlaced([placed, off])).toBe(false);
    expect(allGlbLayersPlaced([placed])).toBe(true);
  });
});
