// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/** Pure helpers for ROI vertex editing gestures on the React scene map. */

import {
  bridgeRings,
  closestPointOnSegment,
  unionPolygons,
  type Pt,
  type Ring,
} from "./polygonGeometry";

/** Max distance (screen px) from an edge for a click to insert a vertex. */
export const EDGE_INSERT_THRESHOLD_PX = 15;
/** Two right clicks within this window delete the whole region. */
export const RIGHT_DOUBLE_CLICK_MS = 400;
/** A region needs at least this many vertices. */
export const MIN_ROI_VERTICES = 3;

export type EdgeHit = {
  /** Index of the vertex preceding the hit edge (insert after it). */
  index: number;
  point: Pt;
  distance: number;
};

/**
 * Nearest point on the ring's boundary to `click`, or null for a degenerate
 * ring. `closed: false` treats the points as an open polyline (no closing edge).
 */
export function closestEdge(
  ring: Ring,
  click: Pt,
  closed = true,
): EdgeHit | null {
  if (ring.length < 2) {
    return null;
  }
  let best: EdgeHit | null = null;
  ring.forEach((a, i) => {
    if (!closed && i === ring.length - 1) {
      return;
    }
    const b = ring[(i + 1) % ring.length];
    const point = closestPointOnSegment(click, a, b);
    const distance = Math.hypot(click[0] - point[0], click[1] - point[1]);
    if (!best || distance < best.distance) {
      best = { index: i, point, distance };
    }
  });
  return best;
}

export function insertVertex<T>(
  points: T[],
  afterIndex: number,
  vertex: T,
): T[] {
  const next = points.slice();
  next.splice(afterIndex + 1, 0, vertex);
  return next;
}

/** Points without vertex `index`, or null when fewer than `min` would remain. */
export function removeVertex<T>(
  points: T[],
  index: number,
  min = MIN_ROI_VERTICES,
): T[] | null {
  if (points.length <= min || index < 0 || index >= points.length) {
    return null;
  }
  return points.filter((_, i) => i !== index);
}

export type MergePick = { uuid: string; index: number };

/**
 * Ctrl+click vertex selection for merging: two vertices on one region, then two
 * on a different one. Clicking a picked vertex again unpicks it.
 */
export function nextMergePicks(
  picks: MergePick[],
  pick: MergePick,
): { picks: MergePick[]; ready: boolean } {
  const same = picks.findIndex(
    (p) => p.uuid === pick.uuid && p.index === pick.index,
  );
  if (same >= 0) {
    return { picks: picks.filter((_, i) => i !== same), ready: false };
  }
  if (picks.length >= 4) {
    return { picks, ready: false };
  }
  if (picks.length === 1 && picks[0].uuid !== pick.uuid) {
    return { picks, ready: false };
  }
  if (picks.length === 2 && picks[0].uuid === pick.uuid) {
    return { picks, ready: false };
  }
  if (picks.length === 3 && picks[2].uuid !== pick.uuid) {
    return { picks, ready: false };
  }
  const next = [...picks, pick];
  return { picks: next, ready: next.length === 4 };
}

export function dropPicksFor(picks: MergePick[], uuid: string): MergePick[] {
  return picks.filter((p) => p.uuid !== uuid);
}

/**
 * One outline from two regions: unioned when they overlap, otherwise bridged
 * along the picked vertices. Null when they can't be joined into a simple shape.
 */
export function mergeRings(
  ringA: Ring,
  picksA: [number, number],
  ringB: Ring,
  picksB: [number, number],
): Ring | null {
  return (
    unionPolygons(ringA, ringB) ??
    bridgeRings(ringA, picksA[0], picksA[1], ringB, picksB[0], picksB[1])
  );
}
