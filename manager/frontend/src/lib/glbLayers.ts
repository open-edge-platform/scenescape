// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/** Keeps the geospatial GLB layers of the open scene mirrored as `glb` viewport entities. */

import { create } from "zustand";
import {
  isEntityPersistDirty,
  markEntityPersistClean,
} from "../viewport/persistStore";
import { getViewportState } from "../viewport/store";
import { glbEntityId, type GlbLayerEntity } from "../viewport/types";
import { glbApi, type GlbLayer } from "./glbApi";
import type { RestError } from "./rest";

type GlbLayerState = {
  /** The scene is geospatial, so the layer endpoints answer. */
  supported: boolean;
  maxLayers: number;
};

export const useGlbLayerStore = create<GlbLayerState>()(() => ({
  supported: false,
  maxLayers: 0,
}));

export function glbLayerToEntity(
  layer: GlbLayer,
  visible = true,
): GlbLayerEntity {
  return {
    id: glbEntityId(layer.id),
    type: "glb",
    name: layer.name,
    visible,
    layerId: layer.id,
    order: layer.order,
    placed: layer.enabled,
    anchor: layer.anchor,
    footprint: layer.footprint_m,
    downloadUrl: layer.download_url,
  };
}

function glbEntities(): GlbLayerEntity[] {
  return Object.values(getViewportState().entities).filter(
    (e): e is GlbLayerEntity => e.type === "glb",
  );
}

let latestLoad = 0;

/** Fetch the layers and mirror them into the viewport store; unsaved anchor edits survive. */
export async function loadGlbLayers(
  authToken: string,
  sceneId: string,
): Promise<void> {
  const load = ++latestLoad;
  let data;
  try {
    data = await glbApi.listLayers(authToken, sceneId);
  } catch (err) {
    if (
      load !== latestLoad ||
      (err as RestError | undefined)?.status !== 400
    ) {
      return;
    }
    // Non-geospatial scenes have no layers; the endpoints refuse them.
    useGlbLayerStore.setState({ supported: false, maxLayers: 0 });
    getViewportState().removeEntities(glbEntities().map((e) => e.id));
    return;
  }
  if (load !== latestLoad) {
    return;
  }
  useGlbLayerStore.setState({ supported: true, maxLayers: data.max_layers });

  const store = getViewportState();
  const keep = new Set(data.layers.map((l) => glbEntityId(l.id)));
  const stale = glbEntities()
    .map((e) => e.id)
    .filter((id) => !keep.has(id));
  if (stale.length > 0) {
    store.removeEntities(stale);
  }

  const clean: string[] = [];
  const next = data.layers.map((layer) => {
    const id = glbEntityId(layer.id);
    const prev = store.entities[id] as GlbLayerEntity | undefined;
    const entity = glbLayerToEntity(layer, prev?.visible ?? true);
    if (prev && isEntityPersistDirty(id)) {
      return { ...entity, name: prev.name, anchor: prev.anchor };
    }
    clean.push(id);
    return entity;
  });
  store.upsertEntities(next);
  for (const id of clean) {
    markEntityPersistClean(id);
  }
}
