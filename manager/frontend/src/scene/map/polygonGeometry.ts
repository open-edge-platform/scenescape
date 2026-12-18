// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/**
 * Pure 2D ring helpers for region editing. Rings are [[x, y], ...] in map
 * pixels. Ported from the legacy `regions/polygon-geometry.js`.
 */

export type Pt = [number, number];
export type Ring = Pt[];

type Hit = { t: number; pt: Pt; key: string };
type AugNode = { pt: Pt; inter: boolean; key: string | null };

/**
 * Outer ring of the union of two overlapping outlines, or null when they are
 * disjoint (nothing to union) or the result can't be trusted.
 */
export function unionPolygons(ringA: Ring, ringB: Ring): Ring | null {
  const areaA = Math.abs(ringSignedArea(ringA));
  const areaB = Math.abs(ringSignedArea(ringB));

  // A real union covers every input vertex, adds no area beyond A+B, and is simple.
  const acceptable = (ring: Ring | null): ring is Ring => {
    if (!ring || ring.length < 3) {
      return false;
    }
    const a = Math.abs(ringSignedArea(ring));
    if (a < Math.max(areaA, areaB) - 0.5 || a > areaA + areaB + 0.5) {
      return false;
    }
    if (!isSimplePolygon(ring)) {
      return false;
    }
    return ringA
      .concat(ringB)
      .every((p) => pointInRing(ring, p) || pointOnRingBoundary(ring, p));
  };

  let result = unionAttempt(ringA, ringB);
  if (acceptable(result)) {
    return result;
  }

  // Shared/collinear edges make the walk degenerate; a sub-pixel nudge breaks
  // the tie without visibly moving the outline.
  const nudged = ringB.map((p): Pt => [p[0] + 1e-4, p[1] + 1e-4]);
  result = unionAttempt(ringA, nudged);
  return acceptable(result) ? result : null;
}

/** One union walk: insert crossings into both rings, then trace the outer boundary. */
function unionAttempt(ringA: Ring, ringB: Ring): Ring | null {
  const A = ensureCCW(ringA);
  const B = ensureCCW(ringB);

  const perEdgeA: Hit[][] = A.map(() => []);
  const perEdgeB: Hit[][] = B.map(() => []);
  let found = 0;

  for (let i = 0; i < A.length; i++) {
    for (let j = 0; j < B.length; j++) {
      const hit = segmentIntersection(
        A[i],
        A[(i + 1) % A.length],
        B[j],
        B[(j + 1) % B.length],
      );
      if (!hit) {
        continue;
      }
      const key = pointKey(hit.point);
      perEdgeA[i].push({ t: hit.t, pt: hit.point, key });
      perEdgeB[j].push({ t: hit.u, pt: hit.point, key });
      found++;
    }
  }

  if (!found) {
    if (pointInRing(B, A[0])) {
      return B.slice();
    }
    if (pointInRing(A, B[0])) {
      return A.slice();
    }
    return null; // disjoint
  }

  const augA = augmentRing(A, perEdgeA);
  const augB = augmentRing(B, perEdgeB);
  const indexA = crossingIndex(augA);
  const indexB = crossingIndex(augB);

  // Start somewhere guaranteed to be on the union's outer boundary.
  let start = -1;
  for (let k = 0; k < augA.length; k++) {
    if (!augA[k].inter && !pointInRing(B, augA[k].pt)) {
      start = k;
      break;
    }
  }
  if (start < 0) {
    return B.slice(); // A lies entirely within B
  }

  const result: Ring = [];
  let onA = true;
  let idx = start;
  const maxSteps = (augA.length + augB.length) * 4;

  for (let step = 0; step < maxSteps; step++) {
    const node = (onA ? augA : augB)[idx];

    if (!result.length || !samePoint(result[result.length - 1], node.pt)) {
      result.push(node.pt);
    }

    // At a crossing, hand over to the other outline to stay on the outside.
    if (node.inter && node.key !== null) {
      const target = (onA ? indexB : indexA)[node.key];
      if (target !== undefined) {
        onA = !onA;
        idx = target;
      }
    }

    idx = (idx + 1) % (onA ? augA : augB).length;

    if (onA && idx === start) {
      if (
        result.length > 1 &&
        samePoint(result[0], result[result.length - 1])
      ) {
        result.pop();
      }
      return result.length >= 3 ? result : null;
    }
  }

  return null; // walk never closed
}

/** Ring vertices with crossing points spliced in, in order along each edge. */
function augmentRing(ring: Ring, perEdge: Hit[][]): AugNode[] {
  const out: AugNode[] = [];

  for (let i = 0; i < ring.length; i++) {
    out.push({ pt: ring[i], inter: false, key: null });

    perEdge[i]
      .slice()
      .sort((a, b) => a.t - b.t)
      .forEach((hit) => {
        const last = out[out.length - 1];
        if (samePoint(last.pt, hit.pt)) {
          last.inter = true;
          last.key = hit.key;
          return;
        }
        out.push({ pt: hit.pt, inter: true, key: hit.key });
      });
  }

  while (out.length > 1 && samePoint(out[0].pt, out[out.length - 1].pt)) {
    if (out[out.length - 1].inter) {
      out[0].inter = true;
      out[0].key = out[out.length - 1].key;
    }
    out.pop();
  }

  return out;
}

function crossingIndex(augmented: AugNode[]): Record<string, number> {
  const index: Record<string, number> = {};
  augmented.forEach((node, i) => {
    if (node.inter && node.key !== null && index[node.key] === undefined) {
      index[node.key] = i;
    }
  });
  return index;
}

function ensureCCW(ring: Ring): Ring {
  return ringSignedArea(ring) < 0 ? ring.slice().reverse() : ring;
}

function pointKey(p: Pt): string {
  return `${p[0].toFixed(6)}|${p[1].toFixed(6)}`;
}

function samePoint(a: Pt, b: Pt): boolean {
  return Math.abs(a[0] - b[0]) < 1e-6 && Math.abs(a[1] - b[1]) < 1e-6;
}

/** Intersection of two segments with both parameters, or null if they don't meet. */
function segmentIntersection(
  p1: Pt,
  p2: Pt,
  p3: Pt,
  p4: Pt,
): { point: Pt; t: number; u: number } | null {
  const d1x = p2[0] - p1[0];
  const d1y = p2[1] - p1[1];
  const d2x = p4[0] - p3[0];
  const d2y = p4[1] - p3[1];

  const denom = d1x * d2y - d1y * d2x;
  if (Math.abs(denom) < 1e-12) {
    return null; // parallel or collinear
  }

  const t = ((p3[0] - p1[0]) * d2y - (p3[1] - p1[1]) * d2x) / denom;
  const u = ((p3[0] - p1[0]) * d1y - (p3[1] - p1[1]) * d1x) / denom;
  if (t < -1e-9 || t > 1 + 1e-9 || u < -1e-9 || u > 1 + 1e-9) {
    return null;
  }

  return { point: [p1[0] + t * d1x, p1[1] + t * d1y], t, u };
}

function pointInRing(ring: Ring, p: Pt): boolean {
  let inside = false;

  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i];
    const [xj, yj] = ring[j];

    if (yi > p[1] !== yj > p[1]) {
      const xint = ((xj - xi) * (p[1] - yi)) / (yj - yi) + xi;
      if (p[0] < xint) {
        inside = !inside;
      }
    }
  }

  return inside;
}

function pointOnRingBoundary(ring: Ring, p: Pt): boolean {
  for (let i = 0; i < ring.length; i++) {
    const a = ring[i];
    const b = ring[(i + 1) % ring.length];
    const len = Math.hypot(b[0] - a[0], b[1] - a[1]);
    if (len < 1e-9) {
      continue;
    }

    const cross = (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]);
    if (Math.abs(cross) / len > 1e-3) {
      continue;
    }

    const dot = (p[0] - a[0]) * (b[0] - a[0]) + (p[1] - a[1]) * (b[1] - a[1]);
    if (dot >= -1e-6 && dot <= len * len + 1e-6) {
      return true;
    }
  }

  return false;
}

/**
 * Build one ring out of two, opening each at the span between its selected
 * vertices and connecting the loose ends. Each outline can open on either of
 * the two spans between its picks, so all combinations are tried and the
 * largest non-self-intersecting result wins (the one that discards the least
 * area).
 */
export function bridgeRings(
  A: Ring,
  ai1: number,
  ai2: number,
  B: Ring,
  bi1: number,
  bi2: number,
): Ring | null {
  if (ai1 < 0 || ai2 < 0 || bi1 < 0 || bi2 < 0) {
    return null;
  }
  if (ai1 === ai2 || bi1 === bi2) {
    return null;
  }

  const aArcs = [ringArc(A, ai2, ai1), ringArc(A, ai1, ai2)];
  const bArcs: Ring[] = [];
  [ringArc(B, bi1, bi2), ringArc(B, bi2, bi1)].forEach((arc) => {
    bArcs.push(arc, arc.slice().reverse());
  });

  let best: { ring: Ring; area: number } | null = null;

  aArcs.forEach((aArc) => {
    bArcs.forEach((bArc) => {
      const ring = aArc.concat(bArc);
      if (ring.length < 3 || !isSimplePolygon(ring)) {
        return;
      }
      const area = Math.abs(ringSignedArea(ring));
      if (!best || area > best.area) {
        best = { ring, area };
      }
    });
  });

  return best ? (best as { ring: Ring }).ring : null;
}

/** Ring vertices from index `from` forward to `to`, both inclusive. */
function ringArc(pts: Ring, from: number, to: number): Ring {
  const arc: Ring = [];
  let i = from;

  for (;;) {
    arc.push(pts[i]);
    if (i === to) {
      break;
    }
    i = (i + 1) % pts.length;
  }

  return arc;
}

export function ringSignedArea(ring: Ring): number {
  let sum = 0;
  for (let i = 0; i < ring.length; i++) {
    const next = ring[(i + 1) % ring.length];
    sum += ring[i][0] * next[1] - next[0] * ring[i][1];
  }
  return sum / 2;
}

/** True when no two non-adjacent edges of the ring cross. */
export function isSimplePolygon(ring: Ring): boolean {
  const n = ring.length;

  for (let i = 0; i < n; i++) {
    for (let j = i + 1; j < n; j++) {
      // Skip edges sharing an endpoint (consecutive, plus the closing wrap-around).
      if (j === i + 1 || (i === 0 && j === n - 1)) {
        continue;
      }
      if (
        segmentsCross(ring[i], ring[(i + 1) % n], ring[j], ring[(j + 1) % n])
      ) {
        return false;
      }
    }
  }

  return true;
}

/** Proper segment intersection (shared endpoints and collinear touching don't count). */
function segmentsCross(p1: Pt, p2: Pt, p3: Pt, p4: Pt): boolean {
  const orientation = (a: Pt, b: Pt, c: Pt): number => {
    const v = (b[1] - a[1]) * (c[0] - b[0]) - (b[0] - a[0]) * (c[1] - b[1]);
    if (v > 1e-9) {
      return 1;
    }
    if (v < -1e-9) {
      return 2;
    }
    return 0;
  };

  const o1 = orientation(p1, p2, p3);
  const o2 = orientation(p1, p2, p4);
  const o3 = orientation(p3, p4, p1);
  const o4 = orientation(p3, p4, p2);

  return o1 !== 0 && o2 !== 0 && o3 !== 0 && o4 !== 0 && o1 !== o2 && o3 !== o4;
}

/** Project point `p` onto segment [a, b], clamped to the segment's endpoints. */
export function closestPointOnSegment(p: Pt, a: Pt, b: Pt): Pt {
  const abx = b[0] - a[0];
  const aby = b[1] - a[1];
  const lengthSq = abx * abx + aby * aby;
  if (lengthSq === 0) {
    return [a[0], a[1]];
  }

  let t = ((p[0] - a[0]) * abx + (p[1] - a[1]) * aby) / lengthSq;
  t = Math.max(0, Math.min(1, t));

  return [a[0] + t * abx, a[1] + t * aby];
}
