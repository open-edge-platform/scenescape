// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/** Pure helpers for editing region points in the 3D viewport. */

import type { Pt, Ring } from "../scene/map/polygonGeometry";
import { closestPointOnSegment } from "../scene/map/polygonGeometry";
import { closestEdge, mergeRings, type MergePick } from "../scene/map/roiEdit";
import { bboxOf } from "./geometrySync";
import type { RegionEntity, ViewportEntity } from "./types";

/** Screen radius (px) within which a press grabs a point. */
export const POINT_HIT_PX = 12;
/** Screen distance (px) from an edge within which a double-click adds a point. */
export const EDGE_HIT_PX = 10;

/** Index of the screen point nearest `click` within `radiusPx`, or null. */
export function nearestPointIndex(
  screen: readonly Pt[],
  click: Pt,
  radiusPx: number,
): number | null {
  let best: number | null = null;
  let bestDist = radiusPx;
  screen.forEach((p, i) => {
    const d = Math.hypot(p[0] - click[0], p[1] - click[1]);
    if (d <= bestDist) {
      best = i;
      bestDist = d;
    }
  });
  return best;
}

/**
 * Where a double-click adds a point: after vertex `after`, at the point on that
 * edge nearest the click's ground position. The edge is chosen on screen; null
 * when no edge is within `edgePx` or the click is on an existing point.
 * `closed: false` is a tripwire polyline, which has no closing edge.
 */
export function edgeInsertion(
  world: Ring,
  screen: Ring,
  click: Pt,
  clickWorld: Pt,
  edgePx: number,
  pointPx: number,
  closed = true,
): { after: number; point: Pt } | null {
  if (nearestPointIndex(screen, click, pointPx) !== null) {
    return null;
  }
  const hit = closestEdge(screen, click, closed);
  if (!hit || hit.distance > edgePx) {
    return null;
  }
  const a = world[hit.index];
  const b = world[(hit.index + 1) % world.length];
  return { after: hit.index, point: closestPointOnSegment(clickWorld, a, b) };
}

/**
 * Picks that still make sense: none unless the selected entity is a region,
 * and only those on existing regions at a point that still exists.
 */
export function validMergePicks(
  picks: MergePick[],
  entities: Record<string, ViewportEntity>,
  selectedId: string | null,
): MergePick[] {
  const selected = selectedId ? entities[selectedId] : undefined;
  if (selected?.type !== "region") {
    return picks.length === 0 ? picks : [];
  }
  const kept = picks.filter((p) => {
    const e = entities[p.uuid];
    return e?.type === "region" && p.index >= 0 && p.index < e.points.length;
  });
  return kept.length === picks.length ? picks : kept;
}

/**
 * Join the two picked regions into the first one. Null when the picks are
 * incomplete or the points cannot form a simple outline.
 */
export function mergeRegionPicks(
  entities: Record<string, ViewportEntity>,
  picks: MergePick[],
): { keep: RegionEntity; removeId: string } | null {
  if (picks.length !== 4) {
    return null;
  }
  const a = entities[picks[0].uuid];
  const b = entities[picks[2].uuid];
  if (a?.type !== "region" || b?.type !== "region" || a.id === b.id) {
    return null;
  }
  const ring = mergeRings(
    a.points,
    [picks[0].index, picks[1].index],
    b.points,
    [picks[2].index, picks[3].index],
  );
  if (!ring) {
    return null;
  }
  const points = ring.map(([x, y]): [number, number] => [x, y]);
  const { min, max } = bboxOf(points);
  return { keep: { ...a, points, min, max }, removeId: b.id };
}
