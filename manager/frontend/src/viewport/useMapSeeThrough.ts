// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect } from "react";
import { setMapSeeThrough } from "../placement/loadSceneObject";
import { useViewportStore } from "./store";
import type { ViewportWorld } from "./world";

/** GLB maps are see-through except while the Move or Rotate tool edits them, which avoids sort flicker. */
export function useMapSeeThrough(world: ViewportWorld | null): void {
  const tool = useViewportStore((s) => s.activeTool);
  const mapStatus = useViewportStore((s) => s.mapStatus);

  useEffect(() => {
    if (!world?.sceneMesh) {
      return;
    }
    setMapSeeThrough(world.sceneMesh, tool !== "move" && tool !== "rotate");
  }, [world, tool, mapStatus]);
}
