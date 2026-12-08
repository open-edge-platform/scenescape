// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/** "Suggest ROIs with OSM": fetch previews and add them as editable, unsaved regions. */

import { restJson } from "./rest";
import { getCsrfToken } from "./session";
import { upsertRoiMeta } from "../scene/map/geometryModel";
import {
  MAX_OSM_BBOX_SPAN_DEG,
  isOsmBboxTooLarge,
  type GeoBounds,
} from "./geoCoords";

type OsmRoiPreview = {
  uuid: string;
  name?: string;
  type?: string;
  points: number[][];
};

type OsmRoiPreviewResponse = {
  rois: OsmRoiPreview[];
  /** Map bearing (deg) the server computed true-north-up points against. */
  bearing?: number;
  /** Scene-local [x, y] pivot for the bearing rotation. */
  center?: [number, number];
};

/**
 * OSM points are true-north-up while the saved map snapshot is rotated by the scene's
 * bearing, so previews need the same rotation to line up with it.
 */
export function rotatePointAroundPivot(
  point: number[],
  pivot: number[],
  bearingDeg: number,
): [number, number] {
  if (!bearingDeg) {
    return [point[0], point[1]];
  }
  const rad = (bearingDeg * Math.PI) / 180;
  const cos = Math.cos(rad);
  const sin = Math.sin(rad);
  const dx = point[0] - pivot[0];
  const dy = point[1] - pivot[1];
  return [pivot[0] + dx * cos - dy * sin, pivot[1] + dx * sin + dy * cos];
}

/**
 * Request OSM ROI previews for a scene. With `bbox`, only ways inside that
 * lon/lat box are fetched (the backend rejects spans over the limit with 400);
 * without it, the scene's map corners are used.
 */
export function fetchOsmRoiPreviews(
  authToken: string,
  sceneId: string,
  bbox?: GeoBounds | null,
): Promise<OsmRoiPreviewResponse> {
  // The view also accepts browser sessions, which DRF checks for CSRF on POST.
  const csrf = getCsrfToken();
  return restJson<OsmRoiPreviewResponse>(
    "POST",
    `/scene/${encodeURIComponent(sceneId)}/osm-roi-previews`,
    authToken,
    bbox
      ? {
          bbox: {
            south: bbox.south,
            west: bbox.west,
            north: bbox.north,
            east: bbox.east,
          },
        }
      : {},
    csrf ? { "X-CSRFToken": csrf } : {},
  );
}

export interface OsmSuggestResult {
  ok: boolean;
  message: string;
}

/**
 * Fetch OSM ROI previews (optionally limited to `bbox`) and add them as
 * unsaved regions. Shared by the Select-area confirm bar and Generate menu.
 * An oversize bbox is rejected locally, before any request is sent.
 */
export async function suggestOsmRois(
  authToken: string,
  sceneId: string,
  bbox?: GeoBounds | null,
): Promise<OsmSuggestResult> {
  if (bbox && isOsmBboxTooLarge(bbox)) {
    return {
      ok: false,
      message: `Selected area is larger than ${MAX_OSM_BBOX_SPAN_DEG}°. Select a smaller area.`,
    };
  }
  try {
    const response = await fetchOsmRoiPreviews(authToken, sceneId, bbox);
    const count = addOsmRoiPreviews(response);
    return {
      ok: true,
      message:
        count > 0
          ? `Added ${count} OSM ROI${count === 1 ? "" : "s"} (unsaved).`
          : "No OSM ROIs found.",
    };
  } catch (err) {
    // restJson rejects with a RestError ({ status, message, body }), not an Error.
    const raw = (err as { message?: unknown } | null)?.message;
    return {
      ok: false,
      message:
        typeof raw === "string" && raw ? raw : "OSM ROI request failed.",
    };
  }
}

/** Adds previews to the geometry model and region editors; the user saves them as usual. */
export function addOsmRoiPreviews(response: OsmRoiPreviewResponse): number {
  const bearing = Number(response.bearing) || 0;
  const pivot = response.center ?? [0, 0];
  for (const roi of response.rois) {
    const points = roi.points.map((p) =>
      rotatePointAroundPivot(p, pivot, bearing),
    );
    const title = roi.name || "";
    upsertRoiMeta(roi.uuid, {
      title,
      points,
      volumetric: false,
      height: 1,
      buffer_size: 0,
      roi_type: roi.type ?? "",
      osm_derived: true,
      range_max: 10,
      sectors: [
        { color: "green", color_min: 0 },
        { color: "yellow", color_min: 2 },
        { color: "red", color_min: 5 },
      ],
    });
    window.dispatchEvent(
      new CustomEvent("ss-roi-form-add", {
        detail: {
          svgId: `roi_${roi.uuid}`,
          uuid: roi.uuid,
          title,
          roiType: roi.type ?? "",
          osmDerived: true,
        },
      }),
    );
  }
  if (response.rois.length > 0) {
    // upsertRoiMeta does not flag dirty state; Save all relies on this event.
    window.dispatchEvent(new CustomEvent("ss-roi-dirty", { detail: true }));
  }
  return response.rois.length;
}
