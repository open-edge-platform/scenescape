// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { create } from "zustand";
import {
  restoreGeometry,
  snapshotGeometry,
  type GeometrySnapshot,
} from "./geometrySync";
import type { MergePick } from "../scene/map/roiEdit";
import type { MapExtent } from "../placement/sceneGeometry";
import { getPersistState } from "./persistStore";
import type {
  AreaSelection,
  ToolId,
  ViewportEntity,
  ViewPreset,
} from "./types";

/** localStorage key shared with the legacy "Visualize ROIs" switch. */
const ROI_COLORS_KEY = "visualize_rois";

function readRoiColorsPref(): boolean {
  try {
    return localStorage.getItem(ROI_COLORS_KEY) === "true";
  } catch {
    return false;
  }
}

function writeRoiColorsPref(on: boolean): void {
  try {
    localStorage.setItem(ROI_COLORS_KEY, on ? "true" : "false");
  } catch {
    /* private mode / quota */
  }
}

/**
 * Scene map load state: `none` = scene has no map (no spinner), `loading` =
 * fetching/decoding it, `ready` = added and framed, `error` = failed.
 */
export type MapStatus = "loading" | "ready" | "error" | "none";

/** Selection slice shared by pruning helpers. */
type SelectionSlice = Pick<ViewportUiState, "selectedId" | "selectedIds">;

/** Drop removed ids from the selection; the primary falls back to the first survivor. */
function pruneSelection(s: SelectionSlice, removed: Set<string>): SelectionSlice {
  const selectedIds = s.selectedIds.filter((id) => !removed.has(id));
  const selectedId =
    s.selectedId && !removed.has(s.selectedId)
      ? s.selectedId
      : (selectedIds[0] ?? null);
  return { selectedId, selectedIds };
}

/** Keep only selected ids that still exist in `entities` (undo/redo). */
function keepExistingSelection(
  s: SelectionSlice,
  entities: Record<string, unknown>,
): SelectionSlice {
  const gone = new Set(s.selectedIds.filter((id) => !(id in entities)));
  return pruneSelection(s, gone);
}

export interface ViewportUiState {
  /** Primary selection (Properties panel target); always a member of `selectedIds`. */
  selectedId: string | null;
  /** Every selected entity id (box-select can add several). */
  selectedIds: string[];
  viewPreset: ViewPreset;
  ortho: boolean;
  showGrid: boolean;
  showLabels: boolean;
  showTrails: boolean;
  showFrustums: boolean;
  activeTool: ToolId;
  /**
   * Camera entity ids whose live JPEGs are projected onto the scene map
   * (legacy "project frame" / "project all frames"). Empty = off.
   */
  projectCameraIds: string[];
  /**
   * Per-camera map-projection opacity 0–1 (Properties). Missing ids use
   * {@link DEFAULT_PROJECT_OPACITY}. Used whenever Project-all is off.
   */
  projectOpacityById: Record<string, number>;
  /**
   * True while the Cameras “Project all” control is engaged. Live opacity then
   * uses {@link projectAllOpacity} as an override; per-camera values are kept
   * for when Project-all is turned off.
   */
  projectAllActive: boolean;
  /** Shared overlay opacity while {@link projectAllActive} is true. */
  projectAllOpacity: number;
  /** Point-cloud camera ids whose live clouds are drawn (Outliner / Properties). */
  pointCloudIds: string[];
  /** Point-cloud ids that keep their last frame and stop requesting new ones. */
  pointCloudPausedIds: string[];
  /** Per-camera cloud opacity 0–1; missing ids use the default. */
  pointCloudOpacityById: Record<string, number>;
  /** Per-camera point size in meters; missing ids use the default. */
  pointCloudSizeById: Record<string, number>;
  /** Global "Clouds" overlay toggle (hides without dropping enabled ids). */
  showPointClouds: boolean;
  /**
   * Box picked with the Select tool (lon/lat on geospatial scenes, scene meters
   * otherwise), or null. Feeds the confirm bar; cleared with Escape or after a
   * successful suggest or delete.
   */
  areaSelection: AreaSelection | null;
  /**
   * Ctrl+clicked points waiting to be merged: two on one region, then two on
   * another; or one end point on each of two tripwires. Dropped once no entity of the
   * same kind is selected.
   */
  mergePicks: MergePick[];
  /** Live occupancy count per region uuid (from scene MQTT region events). */
  regionCounts: Record<string, number>;
  /** Tint region fills by live occupancy ("Visualize ROIs"). */
  showRoiColors: boolean;
  /**
   * Scene `trs_matrix` (local XYZ to ECEF, row-major 4x4) once loaded, or
   * null when the scene has no geospatial transform.
   */
  geoTrs: number[][] | null;
  /** True once the scene fetch that supplies {@link geoTrs} has settled. */
  geoLoaded: boolean;
  /** Bumped by reloadSceneMap; 0 until a reload was requested. */
  mapReloadToken: number;
  mapStatus: MapStatus;
  /** The scene has a flat (image) map, alone or under applied GLB layers. */
  flatMapPresent: boolean;
  /**
   * World extent of the 2D map plane once loaded; null for GLB maps and scenes
   * without a map (no bounds, so live marks are not filtered).
   */
  mapExtent: MapExtent | null;
  /** Live marks hidden this frame for being outside {@link mapExtent}. */
  marksOutsideMap: number;
}

export const DEFAULT_PROJECT_OPACITY = 0.8;
export const DEFAULT_POINT_CLOUD_OPACITY = 0.85;
export const DEFAULT_POINT_CLOUD_SIZE = 0.12;
export const MIN_POINT_CLOUD_SIZE = 0.01;
export const MAX_POINT_CLOUD_SIZE = 0.5;

export function projectOpacityOf(
  byId: Record<string, number>,
  cameraId: string,
): number {
  const v = byId[cameraId];
  if (typeof v !== "number" || !Number.isFinite(v)) {
    return DEFAULT_PROJECT_OPACITY;
  }
  return Math.min(1, Math.max(0, v));
}

function clampOpacity(opacity: number): number {
  return Math.min(1, Math.max(0, opacity));
}

/** Opacity applied to a projector right now (Project-all override or per-cam). */
export function effectiveProjectOpacity(
  s: Pick<
    ViewportUiState,
    "projectAllActive" | "projectAllOpacity" | "projectOpacityById"
  >,
  cameraId: string,
): number {
  if (s.projectAllActive) {
    return clampOpacity(s.projectAllOpacity);
  }
  return projectOpacityOf(s.projectOpacityById, cameraId);
}

export function pointCloudOpacityOf(
  byId: Record<string, number>,
  cameraId: string,
): number {
  const v = byId[cameraId];
  if (typeof v !== "number" || !Number.isFinite(v)) {
    return DEFAULT_POINT_CLOUD_OPACITY;
  }
  return clampOpacity(v);
}

function clampPointSize(size: number): number {
  if (!Number.isFinite(size)) {
    return DEFAULT_POINT_CLOUD_SIZE;
  }
  return Math.min(MAX_POINT_CLOUD_SIZE, Math.max(MIN_POINT_CLOUD_SIZE, size));
}

export function pointCloudSizeOf(
  byId: Record<string, number>,
  cameraId: string,
): number {
  const v = byId[cameraId];
  if (typeof v !== "number" || !Number.isFinite(v)) {
    return DEFAULT_POINT_CLOUD_SIZE;
  }
  return clampPointSize(v);
}

/** Cloud opacity right now (Project-all override or per-camera). */
export function effectivePointCloudOpacity(
  s: Pick<
    ViewportUiState,
    "projectAllActive" | "projectAllOpacity" | "pointCloudOpacityById"
  >,
  cameraId: string,
): number {
  if (s.projectAllActive) {
    return clampOpacity(s.projectAllOpacity);
  }
  return pointCloudOpacityOf(s.pointCloudOpacityById, cameraId);
}

/** Drop removed entity ids from every per-camera live-overlay list. */
function pruneLiveIds(
  s: Pick<
    ViewportUiState,
    "projectCameraIds" | "pointCloudIds" | "pointCloudPausedIds"
  >,
  removed: Set<string>,
): Pick<
  ViewportUiState,
  "projectCameraIds" | "pointCloudIds" | "pointCloudPausedIds"
> {
  return {
    projectCameraIds: s.projectCameraIds.filter((x) => !removed.has(x)),
    pointCloudIds: s.pointCloudIds.filter((x) => !removed.has(x)),
    pointCloudPausedIds: s.pointCloudPausedIds.filter((x) => !removed.has(x)),
  };
}

interface HistorySnapshot {
  /** Non-mark entities only — live marks are never part of undo. */
  entities: Record<string, ViewportEntity>;
  geometry: GeometrySnapshot;
}

/** Camera fields that only move/aim the existing three.js rig (no rebuild). */
const CAMERA_POSE_KEYS = new Set([
  "position",
  "rotation",
  "restRotation",
  "posed",
  "fov",
  "target",
]);

/** Sensor fields that only translate the existing node (no rebuild). */
const SENSOR_POSE_KEYS = new Set(["position"]);

/** Scene map GLB TRS (no mesh rebuild). */
const MAP_POSE_KEYS = new Set(["position", "rotation", "scale"]);

function isPoseOnlyPatch(
  prev: ViewportEntity,
  patch: Partial<ViewportEntity>,
): boolean {
  const keys = Object.keys(patch);
  if (keys.length === 0) {
    return false;
  }
  if (prev.type === "camera") {
    return keys.every((k) => CAMERA_POSE_KEYS.has(k));
  }
  if (prev.type === "sensor") {
    return keys.every((k) => SENSOR_POSE_KEYS.has(k));
  }
  if (prev.type === "map") {
    return keys.every((k) => MAP_POSE_KEYS.has(k));
  }
  if (prev.type === "glb") {
    return keys.every((k) => k === "anchor");
  }
  return false;
}

interface ViewportStore extends ViewportUiState {
  entities: Record<string, ViewportEntity>;
  /**
   * Bumped on structural (non-mark) entity changes so the three.js layer
   * can reconcile without re-hashing on every live-mark update.
   */
  structVersion: number;
  /**
   * Bumped when only camera/sensor pose fields change so the three.js layer
   * can update transforms without disposing and rebuilding meshes.
   */
  poseVersion: number;
  past: HistorySnapshot[];
  future: HistorySnapshot[];
  /**
   * Insert or replace entities by id. Optional `removeIds` apply in the same
   * write (one subscribe) — used by live marks for frame-diff clear + upsert.
   */
  upsertEntities: (
    entities: ViewportEntity[],
    opts?: { fromMarks?: boolean; removeIds?: string[] },
  ) => void;
  /** Partial update of one entity. */
  updateEntity: (id: string, patch: Partial<ViewportEntity>) => void;
  removeEntity: (id: string) => void;
  /** Batch remove by id. `fromMarks` skips structVersion (live track churn). */
  removeEntities: (
    ids: string[],
    opts?: { fromMarks?: boolean },
  ) => void;
  removeEntitiesByType: (type: ViewportEntity["type"]) => void;
  clearEntities: () => void;
  select: (id: string | null) => void;
  /** Replace the selection with `ids`; the first id becomes the primary. */
  selectMany: (ids: string[]) => void;
  setTool: (tool: ToolId) => void;
  /**
   * Bumped when a finished camera, region, or tripwire should open in the
   * outliner with the properties split ready to edit.
   */
  editFocus: number;
  /** Select `id`, return to the Live tool, and request the properties split. */
  beginEditing: (id: string) => void;
  setViewPreset: (preset: ViewPreset) => void;
  setOrtho: (ortho: boolean) => void;
  /**
   * Enable projection for one camera (add) or clear every projector (`null`).
   * Does not turn other cameras off when enabling — use setProjectCameraEnabled
   * to toggle a single id.
   */
  setProjectCamera: (id: string | null) => void;
  setProjectCameraEnabled: (id: string, on: boolean) => void;
  /**
   * Toggle every posed camera's live overlay (legacy "project all sensors"):
   * point-cloud cameras join {@link pointCloudIds}, others
   * {@link projectCameraIds}.
   */
  setProjectAllCameras: (on: boolean) => void;
  setPointCloudEnabled: (id: string, on: boolean) => void;
  setPointCloudPaused: (id: string, paused: boolean) => void;
  setPointCloudOpacity: (cameraId: string, opacity: number) => void;
  setPointCloudSize: (cameraId: string, size: number) => void;
  setShowPointClouds: (show: boolean) => void;
  /** Set or clear the Select-tool area. */
  setAreaSelection: (area: AreaSelection | null) => void;
  /** Drops the box and the entities it selected. */
  clearAreaSelection: () => void;
  setMergePicks: (picks: MergePick[]) => void;
  clearMergePicks: () => void;
  setRegionCount: (regionId: string, count: number) => void;
  setShowRoiColors: (on: boolean) => void;
  /** Record the scene geo transform once its fetch settles (null = none). */
  setGeoContext: (trs: number[][] | null, loaded: boolean) => void;
  setMapStatus: (status: MapStatus) => void;
  setFlatMapPresent: (present: boolean) => void;
  setMapExtent: (extent: MapExtent | null) => void;
  setMarksOutsideMap: (count: number) => void;
  /**
   * Refetch the scene map file and geo transform without a page reload (after
   * the map or its alignment changed). Drops the Select-area box, which was
   * placed with the old transform.
   */
  reloadSceneMap: () => void;
  /** Set stored per-camera opacity (Properties; applies when Project-all is off). */
  setProjectOpacity: (cameraId: string, opacity: number) => void;
  /** Set the Project-all overlay override (does not change per-camera values). */
  setProjectAllOpacity: (opacity: number) => void;
  toggleOverlay: (
    key: "showGrid" | "showLabels" | "showTrails" | "showFrustums",
  ) => void;
  /**
   * Snapshot the current structural state onto the undo stack. Call BEFORE
   * a tool mutation (creation finish, gizmo drag start, delete).
   */
  commitHistory: () => void;
  undo: () => void;
  redo: () => void;
}

const initialUi: ViewportUiState = {
  selectedId: null,
  selectedIds: [],
  viewPreset: "persp",
  ortho: false,
  showGrid: true,
  showLabels: true,
  showTrails: true,
  showFrustums: true,
  activeTool: "live",
  projectCameraIds: [],
  projectOpacityById: {},
  projectAllActive: false,
  projectAllOpacity: DEFAULT_PROJECT_OPACITY,
  pointCloudIds: [],
  pointCloudPausedIds: [],
  pointCloudOpacityById: {},
  pointCloudSizeById: {},
  showPointClouds: true,
  areaSelection: null,
  mergePicks: [],
  regionCounts: {},
  showRoiColors: readRoiColorsPref(),
  geoTrs: null,
  geoLoaded: false,
  mapReloadToken: 0,
  mapStatus: "none",
  flatMapPresent: false,
  mapExtent: null,
  marksOutsideMap: 0,
};

const HISTORY_LIMIT = 50;

function structuralSnapshot(
  entities: Record<string, ViewportEntity>,
): HistorySnapshot {
  const structural: Record<string, ViewportEntity> = {};
  for (const [id, e] of Object.entries(entities)) {
    if (e.type !== "mark") {
      structural[id] = e;
    }
  }
  return { entities: structural, geometry: snapshotGeometry() };
}

/**
 * Scene-graph store for the single-pane 3D viewport. Entities are keyed by
 * id; the three.js layer subscribes and reconciles meshes imperatively
 * (no React re-render per frame).
 */
export const useViewportStore = create<ViewportStore>()((set, get) => ({
  ...initialUi,
  entities: {},
  structVersion: 0,
  poseVersion: 0,
  editFocus: 0,
  past: [],
  future: [],
  upsertEntities: (entities, opts) =>
    set((s) => {
      const removeIds = opts?.removeIds;
      if (
        entities.length === 0 &&
        (!removeIds || removeIds.length === 0)
      ) {
        return s;
      }
      const next = { ...s.entities };
      let selection: SelectionSlice = {
        selectedId: s.selectedId,
        selectedIds: s.selectedIds,
      };
      let liveIds: ReturnType<typeof pruneLiveIds> = {
        projectCameraIds: s.projectCameraIds,
        pointCloudIds: s.pointCloudIds,
        pointCloudPausedIds: s.pointCloudPausedIds,
      };
      if (removeIds?.length) {
        const removed = new Set<string>();
        for (const id of removeIds) {
          if (!(id in next)) {
            continue;
          }
          delete next[id];
          removed.add(id);
          getPersistState().dropBaseline(id);
        }
        if (removed.size > 0) {
          selection = pruneSelection(s, removed);
          liveIds = pruneLiveIds(s, removed);
        }
      }
      for (const e of entities) {
        next[e.id] = e;
      }
      return {
        entities: next,
        ...selection,
        ...liveIds,
        structVersion: opts?.fromMarks ? s.structVersion : s.structVersion + 1,
      };
    }),
  updateEntity: (id, patch) =>
    set((s) => {
      const prev = s.entities[id];
      if (!prev) {
        return s;
      }
      const poseOnly = isPoseOnlyPatch(prev, patch);
      return {
        entities: {
          ...s.entities,
          [id]: { ...prev, ...patch } as ViewportEntity,
        },
        ...(poseOnly
          ? { poseVersion: s.poseVersion + 1 }
          : { structVersion: s.structVersion + 1 }),
      };
    }),
  removeEntity: (id) => get().removeEntities([id]),
  removeEntities: (ids, opts) =>
    set((s) => {
      if (ids.length === 0) {
        return s;
      }
      const next = { ...s.entities };
      const removed = new Set<string>();
      for (const id of ids) {
        if (!(id in next)) {
          continue;
        }
        delete next[id];
        removed.add(id);
        getPersistState().dropBaseline(id);
      }
      if (removed.size === 0) {
        return s;
      }
      return {
        entities: next,
        ...pruneSelection(s, removed),
        ...pruneLiveIds(s, removed),
        structVersion: opts?.fromMarks
          ? s.structVersion
          : s.structVersion + 1,
      };
    }),
  removeEntitiesByType: (type) =>
    set((s) => {
      const next: Record<string, ViewportEntity> = {};
      const removedIds = new Set<string>();
      for (const [id, e] of Object.entries(s.entities)) {
        if (e.type === type) {
          removedIds.add(id);
          getPersistState().dropBaseline(id);
          continue;
        }
        next[id] = e;
      }
      if (removedIds.size === 0) {
        return s;
      }
      return {
        entities: next,
        ...pruneSelection(s, removedIds),
        ...pruneLiveIds(s, removedIds),
        // Live marks are not structural scene graph — avoid mesh rebuilds.
        structVersion:
          type === "mark" ? s.structVersion : s.structVersion + 1,
      };
    }),
  clearEntities: () => {
    getPersistState().clearBaselines();
    return set((s) => ({
      entities: {},
      selectedId: null,
      selectedIds: [],
      projectCameraIds: [],
      pointCloudIds: [],
      pointCloudPausedIds: [],
      structVersion: s.structVersion + 1,
      past: [],
      future: [],
    }));
  },
  select: (id) =>
    set((s) => {
      const selectedIds = id ? [id] : [];
      // Changing selection (including deselect) returns to Live. Same-id
      // reselect keeps the current transform tool so gizmo mode persists.
      if (id === s.selectedId) {
        return { selectedId: id, selectedIds };
      }
      return {
        selectedId: id,
        selectedIds,
        activeTool: "live",
        areaSelection: null,
      };
    }),
  selectMany: (ids) =>
    set({
      selectedId: ids[0] ?? null,
      selectedIds: ids,
    }),
  setTool: (activeTool) =>
    set((s) =>
      activeTool === "select" || !s.areaSelection
        ? { activeTool }
        : {
            activeTool,
            areaSelection: null,
            selectedId: null,
            selectedIds: [],
          },
    ),
  beginEditing: (id) =>
    set((s) => ({
      selectedId: id,
      selectedIds: [id],
      activeTool: "live",
      editFocus: s.editFocus + 1,
    })),
  setViewPreset: (viewPreset) => set({ viewPreset }),
  /**
   * Ortho is the map-style / 2D editing view: always pairs with the top
   * preset so ROIs and tripwires are drawn on a flat plan. Persp restores
   * the angled perspective preset.
   */
  setOrtho: (ortho) =>
    set({
      ortho,
      viewPreset: ortho ? "top" : "persp",
    }),
  setProjectCamera: (id) =>
    set((s) => {
      if (id == null) {
        return { projectCameraIds: [], projectAllActive: false };
      }
      if (s.projectCameraIds.includes(id)) {
        return s.projectAllActive ? { projectAllActive: false } : s;
      }
      return {
        projectCameraIds: [...s.projectCameraIds, id],
        projectAllActive: false,
      };
    }),
  setProjectCameraEnabled: (id, on) =>
    set((s) => {
      const has = s.projectCameraIds.includes(id);
      let projectCameraIds = s.projectCameraIds;
      if (on && !has) {
        projectCameraIds = [...s.projectCameraIds, id];
      } else if (!on && has) {
        projectCameraIds = s.projectCameraIds.filter((x) => x !== id);
      } else {
        return s;
      }
      // Leaving Project-all restores per-camera opacities for remaining ids.
      return {
        projectCameraIds,
        projectAllActive: false,
      };
    }),
  setProjectAllCameras: (on) =>
    set((s) => {
      if (!on) {
        return {
          projectCameraIds: [],
          pointCloudIds: [],
          pointCloudPausedIds: [],
          projectAllActive: false,
        };
      }
      const posed = Object.values(s.entities).filter(
        (e): e is Extract<ViewportEntity, { type: "camera" }> =>
          e.type === "camera" && e.posed,
      );
      return {
        projectCameraIds: posed.filter((e) => !e.pointCloud).map((e) => e.id),
        pointCloudIds: posed.filter((e) => e.pointCloud).map((e) => e.id),
        projectAllActive: true,
        // Keep per-camera opacities intact — override is projectAllOpacity only.
      };
    }),
  setPointCloudEnabled: (id, on) =>
    set((s) => {
      const has = s.pointCloudIds.includes(id);
      if (on === has) {
        return s;
      }
      if (on) {
        return {
          pointCloudIds: [...s.pointCloudIds, id],
          projectAllActive: false,
        };
      }
      return {
        pointCloudIds: s.pointCloudIds.filter((x) => x !== id),
        // Re-enabling starts a fresh stream; a stale pause would show nothing.
        pointCloudPausedIds: s.pointCloudPausedIds.filter((x) => x !== id),
        projectAllActive: false,
      };
    }),
  setPointCloudPaused: (id, paused) =>
    set((s) => {
      const has = s.pointCloudPausedIds.includes(id);
      if (paused === has) {
        return s;
      }
      return {
        pointCloudPausedIds: paused
          ? [...s.pointCloudPausedIds, id]
          : s.pointCloudPausedIds.filter((x) => x !== id),
      };
    }),
  setPointCloudOpacity: (cameraId, opacity) =>
    set((s) => ({
      pointCloudOpacityById: {
        ...s.pointCloudOpacityById,
        [cameraId]: clampOpacity(opacity),
      },
    })),
  setPointCloudSize: (cameraId, size) =>
    set((s) => ({
      pointCloudSizeById: {
        ...s.pointCloudSizeById,
        [cameraId]: clampPointSize(size),
      },
    })),
  setShowPointClouds: (showPointClouds) => set({ showPointClouds }),

  setAreaSelection: (areaSelection) => set({ areaSelection }),
  clearAreaSelection: () =>
    set({ areaSelection: null, selectedId: null, selectedIds: [] }),
  setMergePicks: (mergePicks) => set({ mergePicks }),
  clearMergePicks: () =>
    set((s) => (s.mergePicks.length === 0 ? s : { mergePicks: [] })),
  setRegionCount: (regionId, count) =>
    set((s) =>
      s.regionCounts[regionId] === count
        ? s
        : { regionCounts: { ...s.regionCounts, [regionId]: count } },
    ),
  setShowRoiColors: (showRoiColors) => {
    writeRoiColorsPref(showRoiColors);
    set({ showRoiColors });
  },

  setGeoContext: (trs, loaded) =>
    set({ geoTrs: trs, geoLoaded: loaded }),
  setMapStatus: (mapStatus) =>
    set((s) => (s.mapStatus === mapStatus ? s : { mapStatus })),
  setFlatMapPresent: (flatMapPresent) =>
    set((s) => (s.flatMapPresent === flatMapPresent ? s : { flatMapPresent })),
  setMapExtent: (mapExtent) => set({ mapExtent }),
  setMarksOutsideMap: (marksOutsideMap) =>
    set((s) => (s.marksOutsideMap === marksOutsideMap ? s : { marksOutsideMap })),
  reloadSceneMap: () =>
    set((s) => ({
      mapReloadToken: s.mapReloadToken + 1,
      areaSelection: null,
    })),
  setProjectOpacity: (cameraId, opacity) =>
    set((s) => ({
      projectOpacityById: {
        ...s.projectOpacityById,
        [cameraId]: clampOpacity(opacity),
      },
    })),
  setProjectAllOpacity: (opacity) =>
    set({ projectAllOpacity: clampOpacity(opacity) }),
  toggleOverlay: (key) =>
    set((s) => ({ [key]: !s[key] }) as Partial<ViewportStore>),
  commitHistory: () =>
    set((s) => ({
      past: [...s.past, structuralSnapshot(s.entities)].slice(-HISTORY_LIMIT),
      future: [],
    })),
  undo: () => {
    const s = get();
    const prev = s.past[s.past.length - 1];
    if (!prev) {
      return;
    }
    restoreGeometry(prev.geometry);
    set((state) => {
      const marks: Record<string, ViewportEntity> = {};
      for (const [id, e] of Object.entries(state.entities)) {
        if (e.type === "mark") {
          marks[id] = e;
        }
      }
      return {
        entities: { ...prev.entities, ...marks },
        ...keepExistingSelection(state, prev.entities),
        past: state.past.slice(0, -1),
        future: [...state.future, structuralSnapshot(state.entities)],
        structVersion: state.structVersion + 1,
      };
    });
  },
  redo: () => {
    const s = get();
    const nextSnap = s.future[s.future.length - 1];
    if (!nextSnap) {
      return;
    }
    restoreGeometry(nextSnap.geometry);
    set((state) => {
      const marks: Record<string, ViewportEntity> = {};
      for (const [id, e] of Object.entries(state.entities)) {
        if (e.type === "mark") {
          marks[id] = e;
        }
      }
      return {
        entities: { ...nextSnap.entities, ...marks },
        ...keepExistingSelection(state, nextSnap.entities),
        past: [...state.past, structuralSnapshot(state.entities)],
        future: state.future.slice(0, -1),
        structVersion: state.structVersion + 1,
      };
    });
  },
}));

/** Non-reactive snapshot access for the imperative three.js layer. */
export const getViewportState = useViewportStore.getState;

declare global {
  interface Window {
    /** Debug/test handle for in-browser viewport automation. */
    __ssViewport?: {
      getState: typeof getViewportState;
      store: typeof useViewportStore;
    };
  }
}

if (typeof window !== "undefined") {
  window.__ssViewport = {
    getState: getViewportState,
    store: useViewportStore,
  };
}
