// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { localToLatLng } from "../lib/geoCoords";
import type { GeoBounds } from "../lib/geoCoords";
import type { ViewportEntity } from "./types";

/** Region and tripwire ids with at least one vertex inside the lon/lat box. */
export function entityIdsInArea(
  entities: Record<string, ViewportEntity>,
  trs: readonly (readonly number[])[],
  area: GeoBounds,
): string[] {
  const ids: string[] = [];
  for (const e of Object.values(entities)) {
    if (e.type !== "region" && e.type !== "tripwire") {
      continue;
    }
    const inside = e.points.some(([x, y]) => {
      const { lat, lng } = localToLatLng(trs, x, y);
      return (
        lat >= area.south &&
        lat <= area.north &&
        lng >= area.west &&
        lng <= area.east
      );
    });
    if (inside) {
      ids.push(e.id);
    }
  }
  return ids;
}
