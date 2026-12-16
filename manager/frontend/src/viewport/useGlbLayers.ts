// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect } from "react";
import { loadGlbLayers } from "../lib/glbLayers";
import { getViewportState } from "./store";
import type { ViewportEntity } from "./types";

/** Mirror the scene's geospatial GLB layers into the viewport store as `glb` entities. */
export function useGlbLayers(sceneId: string, authToken: string): void {
  useEffect(() => {
    if (!sceneId || !authToken) {
      return;
    }
    void loadGlbLayers(authToken, sceneId);
    return () => {
      const layers = Object.values(getViewportState().entities).filter(
        (e: ViewportEntity) => e.type === "glb",
      );
      getViewportState().removeEntities(layers.map((e) => e.id));
    };
  }, [sceneId, authToken]);
}
