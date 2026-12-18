// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useRef } from "react";
import {
  BufferGeometry,
  Group,
  Line,
  LineBasicMaterial,
  Mesh,
  MeshBasicMaterial,
  OrthographicCamera,
  PerspectiveCamera,
  SphereGeometry,
  Vector3,
} from "three";
import { useAppToast } from "../components/ToastProvider";
import {
  dropPicksFor,
  insertVertex,
  nextMergePicks,
  removeVertex,
} from "../scene/map/roiEdit";
import { useCalibrateStore } from "./calibrate/calibrateStore";
import {
  bboxOf,
  removeRegionFromModel,
  writeRegionToModel,
  writeTripwireToModel,
} from "./geometrySync";
import {
  EDGE_HIT_PX,
  POINT_HIT_PX,
  edgeInsertion,
  mergeRegionPicks,
  nearestPointIndex,
  validMergePicks,
} from "./regionVertexEdit";
import { getViewportState, useViewportStore } from "./store";
import type { RegionEntity, TripwireEntity } from "./types";
import { floorPoint } from "./useViewportTools";
import type { ViewportWorld } from "./world";

/**
 * Region point editing in the 3D viewport (Live tool, one region or tripwire
 * selected):
 * - drag a point to move it (one undo step per drag);
 * - double-click an edge to add a point (a tripwire starts with two points and
 *   grows this way);
 * - Shift+click a point to remove it;
 * - Ctrl+click two points on the selected region, then two on another region,
 *   to merge them into the first. Picked points stay marked while another
 *   region is selected and are dropped once no region is selected.
 *
 * Registered before useViewportTools so its capture listeners take a press on a
 * point before selection or orbit controls see it.
 */

/** Handle radius in screen pixels (kept constant while zooming). */
const HANDLE_RADIUS_PX = 6;
/** Pointer travel (px) below which a press on a point is a click, not a drag. */
const DRAG_START_PX = 4;
const HANDLE_COLOR = 0xffffff;
const PICK_COLOR = 0xff2d95;
const OUTLINE_COLOR = 0x111111;
const DRAG_LINE_COLOR = 0x0a84ff;
const HANDLE_ORDER = 1000;
/** Selected region's handles draw above picked markers of other regions. */
const SELECTED_ORDER_BOOST = 10;

/** Flat slabs top out at 0.19 m; volumetric regions at their height. */
function handleZ(e: RegionEntity | TripwireEntity): number {
  if (e.type === "tripwire") {
    return 0.12;
  }
  return (e.volumetric && e.height > 0.01 ? e.height : 0.19) + 0.02;
}

/** World size of one screen pixel at `pos`. */
function pixelSize(world: ViewportWorld, pos: Vector3): number {
  const cam = world.getActiveCamera();
  const h = Math.max(world.host.clientHeight, 1);
  if (cam instanceof PerspectiveCamera) {
    return (
      (2 * cam.position.distanceTo(pos) * Math.tan((cam.fov * Math.PI) / 360)) /
      h
    );
  }
  const ortho = cam as OrthographicCamera;
  return (ortho.top - ortho.bottom) / ortho.zoom / h;
}

/** Client-space pixel position of a world point. */
function toScreen(
  world: ViewportWorld,
  x: number,
  y: number,
  z: number,
): [number, number] {
  const rect = world.host.getBoundingClientRect();
  const v = new Vector3(x, y, z).project(world.getActiveCamera());
  return [
    rect.left + (v.x * 0.5 + 0.5) * rect.width,
    rect.top + (-v.y * 0.5 + 0.5) * rect.height,
  ];
}

/** The single selected region or tripwire whose points can be edited right now, if any. */
function editablePath(): RegionEntity | TripwireEntity | null {
  const s = getViewportState();
  if (
    s.activeTool !== "live" ||
    s.selectedIds.length !== 1 ||
    !s.selectedId ||
    useCalibrateStore.getState().active
  ) {
    return null;
  }
  const e = s.entities[s.selectedId];
  return (e?.type === "region" || e?.type === "tripwire") && e.visible !== false
    ? e
    : null;
}

interface Drag {
  id: string;
  index: number;
  /** Pointer offset from the grabbed point, so the point does not jump. */
  grab: [number, number];
  ring: [number, number][];
  startX: number;
  startY: number;
  moved: boolean;
}

export function useRegionVertexEdit(world: ViewportWorld | null): void {
  const toast = useAppToast();
  const toastRef = useRef(toast);
  toastRef.current = toast;

  useEffect(() => {
    if (!world) {
      return;
    }
    const host = world.host;
    const w: ViewportWorld = world;
    const sphere = new SphereGeometry(1, 12, 8);
    const handleMat = new MeshBasicMaterial({
      color: HANDLE_COLOR,
      depthTest: false,
      transparent: true,
    });
    const pickMat = new MeshBasicMaterial({
      color: PICK_COLOR,
      depthTest: false,
      transparent: true,
    });
    const outlineMat = new MeshBasicMaterial({
      color: OUTLINE_COLOR,
      depthTest: false,
      transparent: true,
    });
    const lineMat = new LineBasicMaterial({
      color: DRAG_LINE_COLOR,
      depthTest: false,
      transparent: true,
    });
    let layer: Group | null = null;
    let drag: Drag | null = null;

    const clearLayer = () => {
      if (!layer) {
        return;
      }
      world.scene.remove(layer);
      layer.traverse((o) => {
        if (o instanceof Line) {
          o.geometry.dispose();
        }
      });
      layer = null;
    };

    const addHandle = (
      g: Group,
      x: number,
      y: number,
      z: number,
      picked: boolean,
      base: number,
    ) => {
      for (const [mat, px, order] of [
        [outlineMat, HANDLE_RADIUS_PX * 1.35, base],
        [picked ? pickMat : handleMat, HANDLE_RADIUS_PX, base + 1],
      ] as const) {
        const m = new Mesh(sphere, mat);
        m.position.set(x, y, z);
        m.renderOrder = order;
        m.userData.px = px;
        g.add(m);
      }
    };

    const rebuild = () => {
      clearLayer();
      const s = getViewportState();
      const sel = editablePath();
      const isPicked = (uuid: string, index: number) =>
        s.mergePicks.some((p) => p.uuid === uuid && p.index === index);
      const g = new Group();
      if (sel) {
        const ring = drag && drag.id === sel.id ? drag.ring : sel.points;
        const z = handleZ(sel);
        ring.forEach(([x, y], i) =>
          addHandle(
            g,
            x,
            y,
            z,
            isPicked(sel.id, i),
            HANDLE_ORDER + SELECTED_ORDER_BOOST,
          ),
        );
        if (drag && drag.moved) {
          const line = new Line(
            new BufferGeometry().setFromPoints(
              (sel.type === "region" ? [...ring, ring[0]] : ring).map(
                ([x, y]) => new Vector3(x, y, z),
              ),
            ),
            lineMat,
          );
          line.renderOrder = HANDLE_ORDER + SELECTED_ORDER_BOOST - 1;
          g.add(line);
        }
      }
      // Picked points on regions that are not the selected one stay visible.
      for (const p of s.mergePicks) {
        if (sel && p.uuid === sel.id) {
          continue;
        }
        const e = s.entities[p.uuid];
        const pt = e?.type === "region" ? e.points[p.index] : undefined;
        if (e?.type === "region" && pt && e.visible !== false) {
          addHandle(g, pt[0], pt[1], handleZ(e), true, HANDLE_ORDER);
        }
      }
      world.scene.add(g);
      layer = g;
    };

    const sync = () => {
      const s = getViewportState();
      const picks = validMergePicks(s.mergePicks, s.entities, s.selectedId);
      if (picks !== s.mergePicks) {
        s.setMergePicks(picks);
      }
      rebuild();
    };

    const scaleHandles = () => {
      if (!layer) {
        return;
      }
      for (const child of layer.children) {
        const px = child.userData.px as number | undefined;
        if (px) {
          child.scale.setScalar(pixelSize(world, child.position) * px);
        }
      }
    };
    world.onFrame.add(scaleHandles);

    const unsubStore = useViewportStore.subscribe((s, prev) => {
      if (
        s.selectedId !== prev.selectedId ||
        s.selectedIds !== prev.selectedIds ||
        s.activeTool !== prev.activeTool ||
        s.structVersion !== prev.structVersion ||
        s.mergePicks !== prev.mergePicks
      ) {
        sync();
      }
    });
    const unsubCalibrate = useCalibrateStore.subscribe(rebuild);
    sync();

    const commitPoints = (id: string, points: [number, number][]) => {
      const s = getViewportState();
      const cur = s.entities[id];
      if (cur?.type === "tripwire") {
        const updated: TripwireEntity = {
          ...cur,
          points,
          a: points[0],
          b: points[points.length - 1],
        };
        s.commitHistory();
        s.upsertEntities([updated]);
        writeTripwireToModel(updated);
        return;
      }
      if (cur?.type !== "region") {
        return;
      }
      const { min, max } = bboxOf(points);
      const updated: RegionEntity = { ...cur, points, min, max };
      s.commitHistory();
      s.upsertEntities([updated]);
      writeRegionToModel(updated);
    };

    const dropPicks = (id: string) => {
      const s = getViewportState();
      const next = dropPicksFor(s.mergePicks, id);
      if (next.length !== s.mergePicks.length) {
        s.setMergePicks(next);
      }
    };

    const removePoint = (sel: RegionEntity | TripwireEntity, index: number) => {
      const isRegion = sel.type === "region";
      const next = removeVertex(sel.points, index, isRegion ? 3 : 2);
      if (!next) {
        toastRef.current.show(
          isRegion
            ? "A region needs at least 3 points."
            : "A tripwire needs at least 2 points.",
          "bad",
        );
        return;
      }
      commitPoints(sel.id, next);
      dropPicks(sel.id);
    };

    const runMerge = () => {
      const s = getViewportState();
      const merged = mergeRegionPicks(s.entities, s.mergePicks);
      s.setMergePicks([]);
      if (!merged) {
        toastRef.current.show(
          "Those points cannot be joined into one outline.",
          "bad",
        );
        return;
      }
      s.commitHistory();
      s.upsertEntities([merged.keep]);
      writeRegionToModel(merged.keep);
      removeRegionFromModel(merged.removeId);
      s.removeEntity(merged.removeId);
      s.beginEditing(merged.keep.id);
      toastRef.current.show("Merged regions (unsaved).", "ok");
    };

    const pickPoint = (sel: RegionEntity, index: number) => {
      const s = getViewportState();
      const res = nextMergePicks(s.mergePicks, { uuid: sel.id, index });
      if (res.picks === s.mergePicks) {
        toastRef.current.show(
          "Pick two points on one region, then two on a different region.",
          "bad",
        );
        return;
      }
      s.setMergePicks(res.picks);
      if (res.ready) {
        runMerge();
      }
    };

    const hitPoint = (
      ev: PointerEvent | MouseEvent,
      sel: RegionEntity | TripwireEntity,
    ) => {
      const z = handleZ(sel);
      const screen = sel.points.map(([x, y]) => toScreen(world, x, y, z));
      return nearestPointIndex(screen, [ev.clientX, ev.clientY], POINT_HIT_PX);
    };

    const endDrag = () => {
      window.removeEventListener("pointermove", onDragMove, true);
      window.removeEventListener("pointerup", onDragEnd, true);
      window.removeEventListener("pointercancel", onDragCancel, true);
    };

    function onDragMove(ev: PointerEvent) {
      if (!drag) {
        return;
      }
      ev.stopPropagation();
      if (
        !drag.moved &&
        Math.hypot(ev.clientX - drag.startX, ev.clientY - drag.startY) <
          DRAG_START_PX
      ) {
        return;
      }
      const pt = floorPoint(w, ev);
      if (!pt) {
        return;
      }
      drag.moved = true;
      drag.ring[drag.index] = [pt[0] - drag.grab[0], pt[1] - drag.grab[1]];
      rebuild();
    }

    function onDragEnd(ev: PointerEvent) {
      ev.stopPropagation();
      endDrag();
      const done = drag;
      drag = null;
      if (done?.moved) {
        commitPoints(done.id, done.ring);
      }
      rebuild();
    }

    function onDragCancel() {
      endDrag();
      drag = null;
      rebuild();
    }

    const onPointerDown = (ev: PointerEvent) => {
      if (ev.button !== 0) {
        return;
      }
      const sel = editablePath();
      if (!sel) {
        return;
      }
      const index = hitPoint(ev, sel);
      if (index === null) {
        return;
      }
      // Keep selection and orbit controls out of this press.
      ev.stopImmediatePropagation();
      ev.preventDefault();
      if (ev.ctrlKey || ev.metaKey) {
        if (sel.type === "region") {
          pickPoint(sel, index);
        }
        return;
      }
      if (ev.shiftKey) {
        removePoint(sel, index);
        return;
      }
      const floor = floorPoint(world, ev);
      if (!floor) {
        return;
      }
      const p = sel.points[index];
      drag = {
        id: sel.id,
        index,
        grab: [floor[0] - p[0], floor[1] - p[1]],
        ring: sel.points.map(([x, y]): [number, number] => [x, y]),
        startX: ev.clientX,
        startY: ev.clientY,
        moved: false,
      };
      window.addEventListener("pointermove", onDragMove, true);
      window.addEventListener("pointerup", onDragEnd, true);
      window.addEventListener("pointercancel", onDragCancel, true);
    };

    const onDblClick = (ev: MouseEvent) => {
      const sel = editablePath();
      if (!sel) {
        return;
      }
      const floor = floorPoint(world, ev as PointerEvent);
      if (!floor) {
        return;
      }
      const z = handleZ(sel);
      const screen = sel.points.map(([x, y]) => toScreen(world, x, y, z));
      const hit = edgeInsertion(
        sel.points,
        screen,
        [ev.clientX, ev.clientY],
        floor,
        EDGE_HIT_PX,
        POINT_HIT_PX,
        sel.type === "region",
      );
      if (!hit) {
        return;
      }
      ev.stopImmediatePropagation();
      ev.preventDefault();
      commitPoints(sel.id, insertVertex(sel.points, hit.after, hit.point));
      dropPicks(sel.id);
    };

    // Esc during a drag cancels just the drag.
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape" && drag) {
        ev.stopImmediatePropagation();
        onDragCancel();
      }
    };

    host.addEventListener("pointerdown", onPointerDown, true);
    host.addEventListener("dblclick", onDblClick, true);
    window.addEventListener("keydown", onKey);
    return () => {
      host.removeEventListener("pointerdown", onPointerDown, true);
      host.removeEventListener("dblclick", onDblClick, true);
      window.removeEventListener("keydown", onKey);
      endDrag();
      drag = null;
      unsubStore();
      unsubCalibrate();
      world.onFrame.delete(scaleHandles);
      clearLayer();
      sphere.dispose();
      handleMat.dispose();
      pickMat.dispose();
      outlineMat.dispose();
      lineMat.dispose();
    };
  }, [world]);
}
