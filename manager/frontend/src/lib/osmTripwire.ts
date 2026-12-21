// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/** "Suggest tripwires from OSM": fetch previews and add them as editable, unsaved tripwires. */

import { restJson } from "./rest";
import {
  postOsmPreview,
  osmErrorMessage,
  type OsmSuggestResult,
} from "./osmSuggest";
import { upsertTripMeta, type GeometryPoint } from "../scene/map/geometryModel";
import {
  MAX_OSM_BBOX_SPAN_DEG,
  isOsmBboxTooLarge,
  type GeoBounds,
} from "./geoCoords";

export type OsmTripwireCategory = {
  key: string;
  label: string;
  way_types: string[];
};

export type OsmTripwireCategories = {
  categories: OsmTripwireCategory[];
  way_types: string[];
  limits: {
    min_types: number;
    max_types: number;
    max_pairs: number;
    max_tripwires: number;
  };
};

type OsmTripwirePreview = {
  uuid: string;
  name: string;
  type: string;
  group: string;
  points: number[][];
};

type OsmTripwirePreviewResponse = {
  tripwires: OsmTripwirePreview[];
};

/** Matches MIN_TRIPWIRE_CATEGORIES on the backend; the dialog prefers the fetched limit. */
export const DEFAULT_MIN_TRIPWIRE_TYPES = 2;

export function fetchOsmTripwireCategories(
  authToken: string,
): Promise<OsmTripwireCategories> {
  return restJson<OsmTripwireCategories>(
    "GET",
    "/osm-tripwire-categories",
    authToken,
  );
}

/**
 * Fetch OSM tripwire previews between the chosen categories (optionally limited
 * to `bbox`) and add them as unsaved tripwires. Fewer than `minTypes` categories
 * and an oversize bbox are rejected locally, before any request is sent.
 */
export async function suggestOsmTripwires(
  authToken: string,
  sceneId: string,
  types: string[],
  bbox?: GeoBounds | null,
  minTypes: number = DEFAULT_MIN_TRIPWIRE_TYPES,
): Promise<OsmSuggestResult> {
  if (types.length < minTypes) {
    return {
      ok: false,
      message: `Select at least ${minTypes} categories.`,
    };
  }
  if (bbox && isOsmBboxTooLarge(bbox)) {
    return {
      ok: false,
      message: `Selected area is larger than ${MAX_OSM_BBOX_SPAN_DEG}°. Select a smaller area.`,
    };
  }
  try {
    const response = await postOsmPreview<OsmTripwirePreviewResponse>(
      authToken,
      `/scene/${encodeURIComponent(sceneId)}/osm-tripwire-previews`,
      bbox
        ? {
            types,
            bbox: {
              south: bbox.south,
              west: bbox.west,
              north: bbox.north,
              east: bbox.east,
            },
          }
        : { types },
    );
    const count = addOsmTripwirePreviews(response);
    return {
      ok: true,
      message:
        count > 0
          ? `Added ${count} OSM tripwire${count === 1 ? "" : "s"} (unsaved).`
          : "No OSM tripwires found.",
    };
  } catch (err) {
    return {
      ok: false,
      message: osmErrorMessage(err, "OSM tripwire request failed."),
    };
  }
}

/**
 * Adds previews to the geometry model; the user saves them as usual. The group
 * label becomes the tripwire type, so the Outliner can group by it.
 */
export function addOsmTripwirePreviews(
  response: OsmTripwirePreviewResponse,
): number {
  for (const trip of response.tripwires) {
    upsertTripMeta(trip.uuid, {
      title: trip.name || "",
      points: trip.points.map((p) => [p[0], p[1]] as GeometryPoint),
      tripwire_type: trip.type ?? "",
      osm_derived: true,
    });
  }
  if (response.tripwires.length > 0) {
    // upsertTripMeta does not flag dirty state; Save all relies on this event.
    window.dispatchEvent(new CustomEvent("ss-trip-dirty", { detail: true }));
  }
  return response.tripwires.length;
}
