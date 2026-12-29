// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useMemo, useRef } from "react";
import { frameGateAccepts } from "../lib/ptzPose";
import { refreshCameraStrip } from "../mqtt";
import type { SceneCameraBootstrap } from "../scene/types";
import { useCalibrateStore } from "./calibrate/calibrateStore";
import { cameraLivePose } from "./entities";
import { getPTZState, usePTZStore } from "./ptzStore";
import {
  effectiveProjectOpacity,
  getViewportState,
  useViewportStore,
} from "./store";
import type { CameraProjectionHandle } from "./projection/projectOntoMap";
import type { CameraEntity } from "./types";
import type { ViewportWorld } from "./world";

type StripFrame = {
  src: string;
  /** Acquisition timestamp and PTZ gate generation, set when the frame arrived. */
  timestamp?: string;
  generation?: number;
};

function frameForSensor(sensorId: string): StripFrame | null {
  const imgs = document.querySelectorAll<HTMLImageElement>(
    `img[data-ss-card-sensor="${CSS.escape(sensorId)}"]`,
  );
  for (const img of imgs) {
    const src = img.currentSrc || img.getAttribute("src") || "";
    if (!src || src.includes("offline.png")) {
      continue;
    }
    // Accept a decoded frame even if still classed display-none (first paint).
    if (img.naturalWidth > 0 || src.startsWith("data:image")) {
      const generation = Number(img.dataset.ssFrameGen);
      return {
        src,
        timestamp: img.dataset.ssFrameTs,
        generation:
          img.dataset.ssFrameGen === undefined || !Number.isInteger(generation)
            ? undefined
            : generation,
      };
    }
  }
  return null;
}

type LiveCam = {
  id: string;
  sensorId: string;
  entity: CameraEntity;
  poseKey: string;
};

/** setOpacity shows the mesh; a projection the PTZ gate hid stays hidden. */
function setOpacityKeepHeld(
  handle: CameraProjectionHandle | undefined,
  held: ReadonlySet<string>,
  id: string,
  opacity: number,
): void {
  handle?.setOpacity(opacity);
  if (held.has(id)) {
    handle?.setVisible(false);
  }
}

/**
 * Live map coverage when posed cameras have "Project frame" / "project all
 * frames" enabled (legacy scenecamera.js projectFrame). Calibrate owns the
 * projector for its camera while active; this hook drives every other id.
 */
export function useLiveCameraProjection(
  world: ViewportWorld | null,
  cameras: SceneCameraBootstrap[],
): void {
  const projectCameraIds = useViewportStore((s) => s.projectCameraIds);
  const projectOpacityById = useViewportStore((s) => s.projectOpacityById);
  const projectAllActive = useViewportStore((s) => s.projectAllActive);
  const projectAllOpacity = useViewportStore((s) => s.projectAllOpacity);
  const calibrating = useCalibrateStore((s) => s.active);
  const calibrateCameraId = useCalibrateStore((s) => s.cameraId);
  const entities = useViewportStore((s) => s.entities);

  const liveCams = useMemo((): LiveCam[] => {
    const out: LiveCam[] = [];
    for (const id of projectCameraIds) {
      // Calibrate session drives this camera's projector directly.
      if (calibrating && id === calibrateCameraId) {
        continue;
      }
      const e = entities[id];
      if (!e || e.type !== "camera" || !e.posed) {
        continue;
      }
      const boot = cameras.find((c) => c.id === id);
      if (!boot) {
        continue;
      }
      out.push({
        id,
        sensorId: boot.sensorId,
        entity: e,
        poseKey: `${e.position.join(",")}|${e.rotation.join(",")}|${e.fov}`,
      });
    }
    return out;
  }, [projectCameraIds, entities, cameras, calibrating, calibrateCameraId]);

  const liveKey = liveCams.map((c) => `${c.id}:${c.poseKey}`).join(";");
  const waitToken = useRef(0);
  const tickRef = useRef<(() => void) | null>(null);
  const heldRef = useRef(new Set<string>());

  // A PTZ pose change hides the projected frame until one for the new pose arrives.
  useEffect(() => {
    if (!world) {
      return;
    }
    return usePTZStore.subscribe((s, prev) => {
      const pool = world.projectionPool;
      let changed = false;
      for (const id of getViewportState().projectCameraIds) {
        const cur = s.cameras[id];
        const before = prev.cameras[id];
        if (!cur || cur === before) {
          continue;
        }
        changed = true;
        if (
          cur.gate.generation !== before?.gate.generation ||
          cur.gate.notBefore === Infinity
        ) {
          heldRef.current.add(id);
          pool?.get(id)?.setVisible(false);
        }
      }
      if (changed) {
        refreshCameraStrip();
        tickRef.current?.();
      }
    });
  }, [world]);

  // Drop unposed cameras from the project set (not while seed is loading).
  useEffect(() => {
    if (calibrating) {
      return;
    }
    for (const id of projectCameraIds) {
      const e = entities[id];
      if (e?.type === "camera" && !e.posed) {
        getViewportState().setProjectCameraEnabled(id, false);
      }
    }
  }, [projectCameraIds, entities, calibrating]);

  // Keep pool handles matched to the live project set; poll strip JPEGs.
  useEffect(() => {
    if (!world) {
      return;
    }
    const pool = world.projectionPool;
    if (!pool) {
      return;
    }

    if (liveCams.length === 0) {
      if (!calibrating && projectCameraIds.length === 0) {
        pool.sync([]);
        world.cameraProjection = null;
      } else if (!calibrating) {
        // Project ids exist but none are live-driven (all unposed / missing).
        pool.sync(projectCameraIds);
      }
      return;
    }

    let cancelled = false;
    let poll = 0;
    let observer: MutationObserver | null = null;
    const myWait = ++waitToken.current;
    const lastSrc = new Map<string, string>();
    const lastPose = new Map<string, string>();

    const apply = (cam: LiveCam, frame: StripFrame) => {
      if (cancelled || !frame.src) {
        return;
      }
      const ptz = getPTZState().cameras[cam.id];
      // Frames from a move, or captured for an earlier pose, are not projected.
      if (
        ptz &&
        !frameGateAccepts(ptz.gate, frame.timestamp, frame.generation)
      ) {
        return;
      }
      const live = cameraLivePose(ptz);
      if (live === "hold") {
        return;
      }
      const shown = live ?? cam.entity;
      const poseKey = live
        ? `${shown.position.join(",")}|${shown.rotation.join(",")}|${cam.entity.fov}`
        : cam.poseKey;
      const handle = pool.acquire(cam.id);
      const poseChanged = lastPose.get(cam.id) !== poseKey;
      if (!poseChanged && lastSrc.get(cam.id) === frame.src) {
        return;
      }
      const firstFrame = !lastSrc.has(cam.id);
      lastSrc.set(cam.id, frame.src);
      lastPose.set(cam.id, poseKey);
      const generation = ptz?.gate.generation;
      handle
        .updateFrame(frame.src, {
          fov: cam.entity.fov,
          position: shown.position,
          rotationDeg: shown.rotation,
          reproject: poseChanged || firstFrame,
        })
        .then(() => {
          if (cancelled || !world.projectionPool) {
            return;
          }
          handle.setOpacity(
            effectiveProjectOpacity(getViewportState(), cam.id),
          );
          const now = getPTZState().cameras[cam.id];
          // updateFrame shows the mesh; a move that began while it loaded hides it again.
          const accepted =
            !now || frameGateAccepts(now.gate, frame.timestamp, generation);
          handle.setVisible(accepted);
          if (accepted) {
            heldRef.current.delete(cam.id);
          } else {
            heldRef.current.add(cam.id);
          }
        })
        .catch((err) => console.warn("Live map projection failed", err));
    };

    const tick = () => {
      if (cancelled) {
        return;
      }
      for (const cam of liveCams) {
        const frame = frameForSensor(cam.sensorId);
        if (frame) {
          apply(cam, frame);
        }
      }
    };
    tickRef.current = tick;

    const arm = () => {
      if (cancelled || myWait !== waitToken.current) {
        return;
      }
      if (!world.projectionPool) {
        window.setTimeout(arm, 200);
        return;
      }
      const keep = new Set(projectCameraIds);
      if (calibrating && calibrateCameraId) {
        keep.add(calibrateCameraId);
      }
      pool.sync(keep);
      const st = getViewportState();
      for (const id of keep) {
        setOpacityKeepHeld(
          pool.get(id),
          heldRef.current,
          id,
          effectiveProjectOpacity(st, id),
        );
      }
      refreshCameraStrip();
      tick();

      const root = document.querySelector(".ss-camera-panel") ?? document.body;
      observer = new MutationObserver(tick);
      observer.observe(root, {
        subtree: true,
        attributes: true,
        attributeFilter: ["src", "class"],
      });
      poll = window.setInterval(tick, 400);
    };

    arm();

    return () => {
      cancelled = true;
      tickRef.current = null;
      observer?.disconnect();
      if (poll) {
        window.clearInterval(poll);
      }
    };
    // liveKey stands in for liveCams pose/membership; projectCameraIds for sync.
  }, [
    world,
    liveKey,
    liveCams,
    projectCameraIds,
    calibrating,
    calibrateCameraId,
  ]);

  // Opacity-only updates without reloading textures.
  useEffect(() => {
    if (!world?.projectionPool) {
      return;
    }
    const pool = world.projectionPool;
    const st = {
      projectAllActive,
      projectAllOpacity,
      projectOpacityById,
    };
    for (const id of projectCameraIds) {
      const op = effectiveProjectOpacity(st, id);
      setOpacityKeepHeld(pool.get(id), heldRef.current, id, op);
      if (world.cameraProjection && id === calibrateCameraId) {
        world.cameraProjection.setOpacity(op);
      }
    }
  }, [
    world,
    projectCameraIds,
    projectOpacityById,
    projectAllActive,
    projectAllOpacity,
    calibrateCameraId,
  ]);
}
