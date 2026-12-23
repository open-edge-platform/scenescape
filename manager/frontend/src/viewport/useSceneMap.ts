// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useRef } from "react";
import { Box3, Vector3 } from "three";
import { api } from "../lib/rest";
import { parseTrsMatrix } from "../lib/geoCoords";
import { useGlbLayerStore } from "../lib/glbLayers";
import {
  getMapExtent,
  loadMapImage,
  loadSceneObject,
} from "../placement/loadSceneObject";
import {
  isGlbUrl,
  isSameMapUrl,
  layersPlacedOverMap,
  sceneGeometryFromRest,
  withCacheBust,
  type SceneGeometrySpec,
} from "../placement/sceneGeometry";
import { IDENTITY_POSE } from "../placement/placementTypes";
import { getPersistState } from "./persistStore";
import { createProjectionPool } from "./projection/projectionPool";
import type { ProjectionPool } from "./projection/projectionPool";
import { getViewportState, useViewportStore } from "./store";
import type { MapEntity } from "./types";
import { SCENE_MAP_ENTITY_ID } from "./types";
import type { ViewportWorld } from "./world";

/** Keeps the hybrid base map just under a GLB floor at z=0 so they do not z-fight. */
const HYBRID_BASE_Z_M = -0.05;

export type SceneMapProps = {
  sceneId: string;
  sceneName: string;
  mapUrl: string | null;
  mapScale: number | null;
  authToken: string;
};

/**
 * Load the scene floor map (PNG plane or posed GLB) into `world.mapRoot` and
 * expose a camera-projection pool for coverage overlays (calibrate / live).
 */
export function useSceneMap(
  world: ViewportWorld | null,
  props: SceneMapProps,
): { projectionReady: boolean } {
  const poolRef = useRef<ProjectionPool | null>(null);
  const readyRef = useRef(false);
  const bakedLayersRef = useRef(false);
  const reloadToken = useViewportStore((s) => s.mapReloadToken);
  const layersSupported = useGlbLayerStore((s) => s.supported);
  const mapStatus = useViewportStore((s) => s.mapStatus);

  // The GLB map over a flat base map is the bake of the layers, which show as their own models.
  useEffect(() => {
    if (world?.sceneMesh && bakedLayersRef.current) {
      world.sceneMesh.visible = !layersSupported;
    }
  }, [world, layersSupported, mapStatus]);

  useEffect(() => {
    if (!world || !props.sceneId) {
      return;
    }
    let cancelled = false;

    const clearMap = () => {
      poolRef.current?.dispose();
      poolRef.current = null;
      world.projectionPool = null;
      world.cameraProjection = null;
      while (world.mapRoot.children.length) {
        const child = world.mapRoot.children[0];
        world.mapRoot.remove(child);
        child.traverse((o) => {
          const mesh = o as {
            geometry?: { dispose?: () => void };
            material?:
              | { dispose?: () => void }
              | { dispose?: () => void }[];
          };
          mesh.geometry?.dispose?.();
          if (Array.isArray(mesh.material)) {
            mesh.material.forEach((m) => m.dispose?.());
          } else {
            mesh.material?.dispose?.();
          }
        });
      }
      world.sceneMesh = null;
      // Drop the Outliner singleton when the mesh goes away.
      if (getViewportState().entities[SCENE_MAP_ENTITY_ID]) {
        getViewportState().removeEntity(SCENE_MAP_ENTITY_ID);
      }
      readyRef.current = false;
    };

    const seedMapEntity = (spec: SceneGeometrySpec) => {
      if (!spec.isGlb || layersPlacedOverMap(spec)) {
        if (getViewportState().entities[SCENE_MAP_ENTITY_ID]) {
          getViewportState().removeEntity(SCENE_MAP_ENTITY_ID);
        }
        return;
      }
      const pose = spec.meshPose;
      const entity: MapEntity = {
        id: SCENE_MAP_ENTITY_ID,
        type: "map",
        name: spec.name?.trim() ? `${spec.name} map` : "Scene map",
        visible: true,
        position: [...pose.translation] as [number, number, number],
        rotation: [...pose.rotation] as [number, number, number],
        scale: [...pose.scale] as [number, number, number],
      };
      getViewportState().upsertEntities([entity]);
      getPersistState().captureBaselines([entity.id]);
    };

    // Hybrid scene: the flat map under the GLB shares the scene frame (origin at 0, 0).
    const addHybridBaseMap = async (spec: SceneGeometrySpec) => {
      if (!spec.isGlb || !spec.baseMapUrl) {
        return;
      }
      try {
        const base = await loadSceneObject(
          {
            ...spec,
            mapUrl: withCacheBust(spec.baseMapUrl, reloadToken),
            scale: spec.baseScale ?? spec.scale,
            isGlb: false,
            meshPose: { ...IDENTITY_POSE },
          },
          0xffffff,
          { ...world.textureLimits },
        );
        if (cancelled) {
          return;
        }
        base.position.z = HYBRID_BASE_Z_M;
        world.mapRoot.add(base);
      } catch (err) {
        console.warn("Hybrid base map unavailable", err);
      }
    };

    const frameOrbit = () => {
      const box = new Box3().setFromObject(world.mapRoot);
      if (box.isEmpty()) {
        return;
      }
      const size = new Vector3();
      const center = new Vector3();
      box.getSize(size);
      box.getCenter(center);
      const span = Math.max(size.x, size.y, 8);
      world.orbit.target.copy(center);
      // Ortho reframes as top-down plan sized to the map; persp keeps the
      // angled overview used for the default 3D experience.
      if (getViewportState().ortho) {
        world.setActiveCamera(true);
        return;
      }
      world.perspCam.position.set(
        center.x,
        center.y - span * 0.85,
        center.z + span * 0.65,
      );
      world.perspCam.near = 0.1;
      world.perspCam.far = Math.max(5000, span * 20);
      world.perspCam.updateProjectionMatrix();
      world.orbit.update();
    };

    const bootstrapSpec = (): SceneGeometrySpec | null => {
      if (!props.mapUrl) {
        return null;
      }
      const scale =
        props.mapScale != null &&
        Number.isFinite(props.mapScale) &&
        props.mapScale > 0
          ? props.mapScale
          : null;
      return {
        id: props.sceneId,
        name: props.sceneName,
        mapUrl: props.mapUrl,
        scale,
        isGlb: isGlbUrl(props.mapUrl),
        meshPose: { ...IDENTITY_POSE },
      };
    };

    (async () => {
      clearMap();
      const store = getViewportState();
      store.setGeoContext(null, false);
      let spec = bootstrapSpec();
      // No map in the bootstrap: stay on "none" (no spinner) unless REST finds one.
      store.setMapStatus(spec ? "loading" : "none");

      // Start the image download now, in parallel with the REST call below.
      // It is reused unless REST reports a different map file.
      let prefetch: { url: string; image: Promise<HTMLImageElement> } | null =
        null;
      if (spec?.mapUrl && !spec.isGlb) {
        const url = withCacheBust(spec.mapUrl, reloadToken) as string;
        const image = loadMapImage(url);
        image.catch(() => undefined);
        prefetch = { url, image };
      }

      let geoTrs: number[][] | null = null;
      // Prefer REST for authoritative pixels-per-meter scale and GLB mesh pose.
      if (props.authToken) {
        try {
          const row = await api.getScene(props.authToken, props.sceneId);
          if (cancelled) {
            return;
          }
          geoTrs = parseTrsMatrix(
            (row as { trs_matrix?: unknown } | undefined)?.trs_matrix ?? null,
          );
          const fromRest = sceneGeometryFromRest(row ?? {});
          if (fromRest.mapUrl) {
            spec = {
              ...fromRest,
              id: fromRest.id || props.sceneId,
              name: fromRest.name || props.sceneName,
              // Keep a bootstrap scale only if REST omitted it.
              scale: fromRest.scale ?? spec?.scale ?? null,
            };
          } else if (spec && fromRest.scale) {
            spec = { ...spec, scale: fromRest.scale };
          }
        } catch (err) {
          console.warn("Scene map REST fetch failed", err);
        }
      }
      if (cancelled) {
        return;
      }
      getViewportState().setGeoContext(geoTrs, true);
      if (!spec?.mapUrl) {
        getViewportState().setFlatMapPresent(false);
        getViewportState().setMapStatus("none");
        return;
      }
      getViewportState().setFlatMapPresent(
        !spec.isGlb || Boolean(spec.baseMapUrl),
      );
      getViewportState().setMapStatus("loading");
      const mapUrl = withCacheBust(spec.mapUrl, reloadToken);
      spec = { ...spec, mapUrl };
      const reuse =
        prefetch && !spec.isGlb && isSameMapUrl(prefetch.url, mapUrl)
          ? prefetch.image
          : undefined;
      try {
        const object = await loadSceneObject(spec, 0xffffff, {
          image: reuse,
          ...world.textureLimits,
        });
        if (cancelled) {
          return;
        }
        world.mapRoot.add(object);
        world.sceneMesh = object;
        bakedLayersRef.current = layersPlacedOverMap(spec);
        object.visible =
          !bakedLayersRef.current || !useGlbLayerStore.getState().supported;
        try {
          poolRef.current = createProjectionPool(object, world.mapRoot);
          world.projectionPool = poolRef.current;
        } catch (err) {
          console.warn("Camera projection layer unavailable", err);
        }
        seedMapEntity(spec);
        await addHybridBaseMap(spec);
        if (cancelled) {
          return;
        }
        frameOrbit();
        readyRef.current = true;
        // Only 2D planes have a defined extent; GLB maps stay unbounded.
        getViewportState().setMapExtent(getMapExtent(object));
        getViewportState().setMapStatus("ready");
      } catch (err) {
        console.warn("Failed to load scene map into 3D viewport", err);
        if (!cancelled) {
          getViewportState().setMapStatus("error");
        }
      }
    })();

    return () => {
      cancelled = true;
      clearMap();
      getViewportState().setGeoContext(null, false);
      getViewportState().setMapExtent(null);
      getViewportState().setFlatMapPresent(false);
      getViewportState().setMapStatus("none");
    };
  }, [
    world,
    props.sceneId,
    props.sceneName,
    props.mapUrl,
    props.mapScale,
    props.authToken,
    reloadToken,
  ]);

  return { projectionReady: readyRef.current };
}
