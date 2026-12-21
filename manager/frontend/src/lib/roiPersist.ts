// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { api } from "./rest";
import { isDroppedOnSave } from "../scene/editors/roiGroups";
import {
  clearOsmDerivedFlags,
  getRoiList,
  getTripwireList,
  publishGeometry,
  rekeyRoi,
  rekeyTripwire,
} from "../scene/map/geometryModel";

type RoiDraft = {
  title?: string;
  uuid?: string;
  points?: number[][];
  volumetric?: boolean;
  height?: number;
  buffer_size?: number;
  roi_type?: string;
  type?: string;
  osm_derived?: boolean;
  range_max?: number;
  sectors?:
    | { color: string; color_min: number }[]
    | {
        thresholds?: { color: string; color_min: number }[];
        range_max?: number;
      };
};

type TripDraft = {
  title?: string;
  uuid?: string;
  points?: number[][];
  height?: number;
  type?: string;
};

function parseHiddenJson<T>(id: string): T[] {
  const el = document.getElementById(id) as HTMLInputElement | null;
  if (!el?.value) {
    return [];
  }
  try {
    const parsed = JSON.parse(el.value) as unknown;
    return Array.isArray(parsed) ? (parsed as T[]) : [];
  } catch {
    return [];
  }
}

function occupancyFromDraft(roi: RoiDraft): {
  sectors: { color: string; color_min: number }[];
  range_max: number;
} | null {
  const raw = roi.sectors;
  if (Array.isArray(raw)) {
    if (typeof roi.range_max !== "number") {
      return null;
    }
    return { sectors: raw, range_max: roi.range_max };
  }
  if (raw && Array.isArray(raw.thresholds)) {
    const rangeMax =
      typeof raw.range_max === "number"
        ? raw.range_max
        : typeof roi.range_max === "number"
          ? roi.range_max
          : 10;
    return { sectors: raw.thresholds, range_max: rangeMax };
  }
  return null;
}

function regionBatchPayload(roi: RoiDraft): Record<string, unknown> {
  const payload: Record<string, unknown> = {
    uuid: roi.uuid || "",
    title: (roi.title || "").trim() || `roi_${roi.uuid || "new"}`,
    points: roi.points || [],
    volumetric: Boolean(roi.volumetric),
    height: typeof roi.height === "number" ? roi.height : 1,
    buffer_size: typeof roi.buffer_size === "number" ? roi.buffer_size : 0,
    type: roi.roi_type ?? roi.type ?? "",
  };
  const occ = occupancyFromDraft(roi);
  if (occ) {
    payload.sectors = occ.sectors;
    payload.range_max = occ.range_max;
  }
  return payload;
}

function tripBatchPayload(trip: TripDraft): Record<string, unknown> {
  return {
    uuid: trip.uuid || "",
    title: (trip.title || "").trim() || `tripwire_${trip.uuid || "new"}`,
    points: trip.points || [],
    ...(typeof trip.height === "number" ? { height: trip.height } : {}),
    ...(typeof trip.type === "string" ? { type: trip.type } : {}),
  };
}

export type PersistGeometryOptions = {
  /** When true, load hidden `#id_rois` / `#tripwires` into the model first (test inject). */
  preferHidden?: boolean;
  /** Save only this region; other regions and tripwires are not written. */
  onlyRegionId?: string;
};

export type PersistIdMap = Record<string, string>;

export type PersistGeometryResult = {
  roiIds: PersistIdMap;
  tripIds: PersistIdMap;
};

type ModelRoi = ReturnType<typeof getRoiList>[number];

function roiDraftFromModel(r: ModelRoi): RoiDraft {
  return {
    uuid: r.uuid,
    title: r.title,
    points: r.points,
    volumetric: r.volumetric,
    height: r.height,
    buffer_size: r.buffer_size,
    roi_type: r.roi_type,
    osm_derived: r.osm_derived,
    range_max: r.range_max,
    sectors: r.sectors,
  };
}

/** Upsert one region through the single-region endpoint; other geometry is not written. */
async function persistSingleRegion(
  authToken: string,
  sceneId: string,
  regionId: string,
): Promise<PersistGeometryResult> {
  const roi = getRoiList().find((r) => r.uuid === regionId);
  if (!roi) {
    return { roiIds: {}, tripIds: {} };
  }
  const result = await api.saveSceneRegion(
    authToken,
    sceneId,
    regionBatchPayload(roiDraftFromModel(roi)),
  );
  const roiIds: PersistIdMap = { ...(result.roi_ids || {}) };
  clearOsmDerivedFlags([regionId]);
  const newId = roiIds[regionId];
  if (newId && rekeyRoi(regionId, newId)) {
    publishGeometry();
  }
  return { roiIds, tripIds: {} };
}

/**
 * Atomically sync ROI / tripwire geometry via the scene geometry batch endpoint.
 * Callers harvest Snap → model when needed; this path does not scrape the form.
 * `isTripwireHidden` reports viewport visibility by tripwire uuid; a hidden
 * unsaved OSM suggestion is not written.
 */
export async function persistSceneGeometry(
  authToken: string,
  sceneId: string,
  options?: PersistGeometryOptions,
  isTripwireHidden?: (uuid: string) => boolean,
): Promise<PersistGeometryResult> {
  if (options?.onlyRegionId) {
    return persistSingleRegion(authToken, sceneId, options.onlyRegionId);
  }
  let rois: RoiDraft[];
  let trips: TripDraft[];

  if (options?.preferHidden) {
    rois = parseHiddenJson<RoiDraft>("id_rois");
    trips = parseHiddenJson<TripDraft>("tripwires");
  } else {
    // The typed geometry model is the source of truth (3D viewport / editors).
    rois = getRoiList()
      .filter((r) => !isDroppedOnSave(r))
      .map(roiDraftFromModel);
    trips = getTripwireList()
      .filter((t) => !(t.osm_derived && isTripwireHidden?.(t.uuid)))
      .map((t) => ({
        uuid: t.uuid,
        title: t.title,
        points: t.points,
        type: t.tripwire_type,
      }));
  }

  const result = await api.saveSceneGeometry(authToken, sceneId, {
    rois: rois.map(regionBatchPayload),
    tripwires: trips.map(tripBatchPayload),
  });

  const roiIds: PersistIdMap = { ...(result.roi_ids || {}) };
  const tripIds: PersistIdMap = { ...(result.trip_ids || {}) };

  // Saved suggestions must stop being treated as unsaved, or a later batch
  // with their group unchecked would delete them on the server.
  clearOsmDerivedFlags(
    [...rois, ...trips]
      .map((r) => r.uuid)
      .filter((u): u is string => Boolean(u)),
  );

  let remapped = false;
  for (const [oldId, newId] of Object.entries(roiIds)) {
    if (rekeyRoi(oldId, newId)) {
      remapped = true;
    }
  }
  for (const [oldId, newId] of Object.entries(tripIds)) {
    if (rekeyTripwire(oldId, newId)) {
      remapped = true;
    }
  }
  if (remapped) {
    publishGeometry();
  }

  return { roiIds, tripIds };
}

declare global {
  interface Window {
    stringifyRois?: () => void;
    stringifyTripwires?: () => void;
    ssUseReactMap?: boolean;
    ssPersistGeometry?: (
      options?: PersistGeometryOptions | string[],
    ) => void | Promise<PersistGeometryResult | void>;
  }
}
