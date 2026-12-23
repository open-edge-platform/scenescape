// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { boundsOfLocalPoints, localToLatLng } from "../lib/geoCoords";
import type { GeoBounds } from "../lib/geoCoords";
import type { AreaSelection, ViewportEntity } from "./types";

type Trs = readonly (readonly number[])[];

function areaCandidates(entities: Record<string, ViewportEntity>) {
  return Object.values(entities).filter(
    (e) => e.type === "region" || e.type === "tripwire",
  ) as Extract<ViewportEntity, { type: "region" | "tripwire" }>[];
}

/** Region, tripwire and GLB layer ids inside the lon/lat box (layers by their anchor). */
export function entityIdsInArea(
  entities: Record<string, ViewportEntity>,
  trs: Trs,
  area: GeoBounds,
): string[] {
  const inBox = (lat: number, lng: number) =>
    lat >= area.south &&
    lat <= area.north &&
    lng >= area.west &&
    lng <= area.east;
  const ids: string[] = [];
  for (const e of areaCandidates(entities)) {
    const inside = e.points.some(([x, y]) => {
      const { lat, lng } = localToLatLng(trs, x, y);
      return inBox(lat, lng);
    });
    if (inside) {
      ids.push(e.id);
    }
  }
  for (const e of Object.values(entities)) {
    if (e.type === "glb" && inBox(e.anchor.lat, e.anchor.lng)) {
      ids.push(e.id);
    }
  }
  return ids;
}

/** Region and tripwire ids with at least one vertex inside the scene-meters box. */
export function entityIdsInLocalArea(
  entities: Record<string, ViewportEntity>,
  min: readonly [number, number],
  max: readonly [number, number],
): string[] {
  return areaCandidates(entities)
    .filter((e) =>
      e.points.some(
        ([x, y]) => x >= min[0] && x <= max[0] && y >= min[1] && y <= max[1],
      ),
    )
    .map((e) => e.id);
}

/** Ids selected by an area; a geo area with no transform selects nothing. */
export function entityIdsInSelection(
  entities: Record<string, ViewportEntity>,
  area: AreaSelection,
  trs: Trs | null,
): string[] {
  if (area.kind === "local") {
    return entityIdsInLocalArea(entities, area.min, area.max);
  }
  return trs ? entityIdsInArea(entities, trs, area.bounds) : [];
}

/** Box dragged between two ground points: lon/lat when `trs` is set, else meters. */
export function areaFromDrag(
  trs: Trs | null,
  a: readonly [number, number],
  b: readonly [number, number],
): AreaSelection {
  const min: [number, number] = [Math.min(a[0], b[0]), Math.min(a[1], b[1])];
  const max: [number, number] = [Math.max(a[0], b[0]), Math.max(a[1], b[1])];
  if (trs) {
    return { kind: "geo", bounds: boundsOfLocalPoints(trs, [a, b]), min, max };
  }
  return { kind: "local", min, max };
}
