// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/** Pure helpers for editing region points in the 3D viewport. */

import type { Pt, Ring } from "../scene/map/polygonGeometry";
import { closestPointOnSegment } from "../scene/map/polygonGeometry";
import { mergeRings, type MergePick } from "../scene/map/roiEdit";
import { bboxOf } from "./geometrySync";
import type { RegionEntity, TripwireEntity, ViewportEntity } from "./types";

/** Screen radius (px) within which a press grabs a point. */
export const POINT_HIT_PX = 12;
/** Screen distance (px) from an edge within which a double-click adds a point. */
export const EDGE_HIT_PX = 10;
/** A tripwire is a polyline; two points are enough to cross. */
export const MIN_TRIPWIRE_POINTS = 2;
/** Picked tripwire points closer than this (world units) merge into one point. */
const MERGE_COINCIDE_EPS = 1e-6;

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
 * when no edge is within `edgePx` or the click is on an existing point. An open
 * polyline (`closed` false) has no edge back from its last point to its first.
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
  const hit = nearestEdge(screen, click, closed);
  if (!hit || hit.distance > edgePx) {
    return null;
  }
  const a = world[hit.index];
  const b = world[(hit.index + 1) % world.length];
  return { after: hit.index, point: closestPointOnSegment(clickWorld, a, b) };
}

/** Screen edge nearest `click`; open polylines skip the closing edge. */
function nearestEdge(
  ring: Ring,
  click: Pt,
  closed: boolean,
): { index: number; distance: number } | null {
  const count = closed ? ring.length : ring.length - 1;
  let best: { index: number; distance: number } | null = null;
  for (let i = 0; i < count; i++) {
    const p = closestPointOnSegment(
      click,
      ring[i],
      ring[(i + 1) % ring.length],
    );
    const distance = Math.hypot(click[0] - p[0], click[1] - p[1]);
    if (!best || distance < best.distance) {
      best = { index: i, distance };
    }
  }
  return best;
}

function isLine(
  e: ViewportEntity | undefined,
): e is RegionEntity | TripwireEntity {
  return e?.type === "region" || e?.type === "tripwire";
}

/**
 * Picks that still make sense: none unless a region or tripwire is selected,
 * and only those on entities of the selected kind at a point that still exists.
 */
export function validMergePicks(
  picks: MergePick[],
  entities: Record<string, ViewportEntity>,
  selectedId: string | null,
): MergePick[] {
  const selected = selectedId ? entities[selectedId] : undefined;
  if (!isLine(selected)) {
    return picks.length === 0 ? picks : [];
  }
  const kept = picks.filter((p) => {
    const e = entities[p.uuid];
    return (
      isLine(e) &&
      e.type === selected.type &&
      p.index >= 0 &&
      p.index < e.points.length
    );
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

/**
 * Pick one point on each of two different tripwires. Ctrl+clicking a picked
 * point again unpicks it. `picks` comes back unchanged when the pick is
 * rejected; `ready` is true once two tripwires are picked.
 */
export function nextTripwirePicks(
  picks: MergePick[],
  pick: MergePick,
): { picks: MergePick[]; ready: boolean } {
  const at = picks.findIndex(
    (p) => p.uuid === pick.uuid && p.index === pick.index,
  );
  if (at >= 0) {
    return { picks: picks.filter((_, i) => i !== at), ready: false };
  }
  if (picks.length >= 2 || picks.some((p) => p.uuid === pick.uuid)) {
    return { picks, ready: false };
  }
  const next = [...picks, pick];
  return { picks: next, ready: next.length === 2 };
}

const SIGN_EPS = 1e-9;

function sign(v: number): number {
  return Math.abs(v) < SIGN_EPS ? 0 : Math.sign(v);
}

/** True when two segments share any point, including touching and overlap. */
function segmentsTouch(p1: Pt, p2: Pt, p3: Pt, p4: Pt): boolean {
  const orient = (o: Pt, a: Pt, b: Pt) =>
    sign((a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]));
  const onSegment = (p: Pt, a: Pt, b: Pt) =>
    Math.min(a[0], b[0]) <= p[0] &&
    p[0] <= Math.max(a[0], b[0]) &&
    Math.min(a[1], b[1]) <= p[1] &&
    p[1] <= Math.max(a[1], b[1]);
  const d1 = orient(p3, p4, p1);
  const d2 = orient(p3, p4, p2);
  const d3 = orient(p1, p2, p3);
  const d4 = orient(p1, p2, p4);
  if (d1 * d2 < 0 && d3 * d4 < 0) {
    return true;
  }
  return (
    (d1 === 0 && onSegment(p1, p3, p4)) ||
    (d2 === 0 && onSegment(p2, p3, p4)) ||
    (d3 === 0 && onSegment(p3, p1, p2)) ||
    (d4 === 0 && onSegment(p4, p1, p2))
  );
}

/** True when no two non-adjacent segments of the open polyline touch. */
function isSimplePolyline(points: Pt[]): boolean {
  for (let i = 0; i < points.length - 1; i++) {
    for (let j = i + 2; j < points.length - 1; j++) {
      if (segmentsTouch(points[i], points[i + 1], points[j], points[j + 1])) {
        return false;
      }
    }
  }
  return true;
}

/**
 * Join two picked tripwires at their picked end points. The first keeps its
 * points up to its pick, a wall runs to the second's pick, and the second's
 * points follow. Coincident picks become one point. Null when a pick is not an
 * end point or the joined line would cross itself.
 */
export function mergeTripwirePicks(
  entities: Record<string, ViewportEntity>,
  picks: MergePick[],
): { keep: TripwireEntity; removeId: string } | null {
  if (picks.length !== 2) {
    return null;
  }
  const a = entities[picks[0].uuid];
  const b = entities[picks[1].uuid];
  if (a?.type !== "tripwire" || b?.type !== "tripwire" || a.id === b.id) {
    return null;
  }
  const isEnd = (e: TripwireEntity, index: number) =>
    index === 0 || index === e.points.length - 1;
  if (!isEnd(a, picks[0].index) || !isEnd(b, picks[1].index)) {
    return null;
  }
  const pa = a.points[picks[0].index];
  const pb = b.points[picks[1].index];
  const coincide =
    Math.hypot(pa[0] - pb[0], pa[1] - pb[1]) < MERGE_COINCIDE_EPS;
  const first =
    picks[0].index === a.points.length - 1 ? a.points : [...a.points].reverse();
  const second = picks[1].index === 0 ? b.points : [...b.points].reverse();
  const joined = coincide ? second.slice(1) : second;
  const points: [number, number][] = [...first, ...joined].map(([x, y]) => [
    x,
    y,
  ]);
  if (!isSimplePolyline(points)) {
    return null;
  }
  return {
    keep: {
      ...a,
      points,
      a: points[0],
      b: points[points.length - 1],
    },
    removeId: b.id,
  };
}
