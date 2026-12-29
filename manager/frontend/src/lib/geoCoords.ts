// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/**
 * Pure WGS84 helpers for converting between scene-local map coordinates and
 * geographic (lon/lat) bounds. The scene `trs_matrix` is a row-major 4x4
 * affine transform from local XYZ to ECEF, matching `scene_common.earth_lla`.
 */

/** Geographic bounding box in degrees (WGS84). */
export interface GeoBounds {
  south: number;
  west: number;
  north: number;
  east: number;
}

/**
 * Largest per-axis bbox span (degrees) accepted by the OSM ROI endpoint.
 * Mirrors `MAX_BBOX_SPAN_DEG` in the backend `osm_query` module.
 */
export const MAX_OSM_BBOX_SPAN_DEG = 0.05;

const EQUATORIAL_RADIUS_M = 6378137.0;
const POLAR_RADIUS_M = 6356752.314245;
const E_SQUARED =
  1 -
  (POLAR_RADIUS_M * POLAR_RADIUS_M) /
    (EQUATORIAL_RADIUS_M * EQUATORIAL_RADIUS_M);

const DEG_TO_RAD = Math.PI / 180;
const RAD_TO_DEG = 180 / Math.PI;

type Vec3 = [number, number, number];

/**
 * Validate a raw `trs_matrix` payload. Returns a 4x4 copy when every entry
 * is a finite number, otherwise `null`.
 */
export function parseTrsMatrix(raw: unknown): number[][] | null {
  if (!Array.isArray(raw) || raw.length !== 4) {
    return null;
  }
  const rows: number[][] = [];
  for (const row of raw) {
    if (!Array.isArray(row) || row.length !== 4) {
      return null;
    }
    if (
      !row.every((v: unknown) => typeof v === "number" && Number.isFinite(v))
    ) {
      return null;
    }
    rows.push([...(row as number[])]);
  }
  return rows;
}

/**
 * Invert a 4x4 matrix (row-major) with Gauss-Jordan elimination and partial
 * pivoting. Returns `null` when the matrix is singular.
 */
export function invertMatrix4(
  m: readonly (readonly number[])[],
): number[][] | null {
  const n = 4;
  const a = m.map((row) => [...row]);
  const inv = Array.from({ length: n }, (_, i) =>
    Array.from({ length: n }, (_, j) => (i === j ? 1 : 0)),
  );
  for (let col = 0; col < n; col++) {
    let pivot = col;
    for (let r = col + 1; r < n; r++) {
      if (Math.abs(a[r][col]) > Math.abs(a[pivot][col])) {
        pivot = r;
      }
    }
    if (Math.abs(a[pivot][col]) < 1e-12) {
      return null;
    }
    [a[col], a[pivot]] = [a[pivot], a[col]];
    [inv[col], inv[pivot]] = [inv[pivot], inv[col]];
    const p = a[col][col];
    for (let j = 0; j < n; j++) {
      a[col][j] /= p;
      inv[col][j] /= p;
    }
    for (let r = 0; r < n; r++) {
      if (r === col) {
        continue;
      }
      const f = a[r][col];
      if (f === 0) {
        continue;
      }
      for (let j = 0; j < n; j++) {
        a[r][j] -= f * a[col][j];
        inv[r][j] -= f * inv[col][j];
      }
    }
  }
  return inv;
}

/** Apply an affine 4x4 (row-major) transform to a point. */
export function applyMatrix4(m: readonly (readonly number[])[], p: Vec3): Vec3 {
  const [x, y, z] = p;
  return [
    m[0][0] * x + m[0][1] * y + m[0][2] * z + m[0][3],
    m[1][0] * x + m[1][1] * y + m[1][2] * z + m[1][3],
    m[2][0] * x + m[2][1] * y + m[2][2] * z + m[2][3],
  ];
}

/** Geodetic latitude/longitude/altitude (degrees, meters) to ECEF meters. */
export function latLngAltToEcef(lat: number, lng: number, alt: number): Vec3 {
  const phi = lat * DEG_TO_RAD;
  const lam = lng * DEG_TO_RAD;
  const sinPhi = Math.sin(phi);
  const cosPhi = Math.cos(phi);
  const n = EQUATORIAL_RADIUS_M / Math.sqrt(1 - E_SQUARED * sinPhi * sinPhi);
  return [
    (n + alt) * cosPhi * Math.cos(lam),
    (n + alt) * cosPhi * Math.sin(lam),
    ((1 - E_SQUARED) * n + alt) * sinPhi,
  ];
}

/**
 * ECEF meters to geodetic latitude/longitude (degrees) and altitude (meters).
 * Iterative solution; accurate well beyond map-scale needs away from the poles.
 */
export function ecefToLatLngAlt(p: Vec3): {
  lat: number;
  lng: number;
  alt: number;
} {
  const [x, y, z] = p;
  const horiz = Math.hypot(x, y);
  const lng = Math.atan2(y, x);
  let lat = Math.atan2(z, horiz * (1 - E_SQUARED));
  let alt = 0;
  for (let i = 0; i < 10; i++) {
    const sinLat = Math.sin(lat);
    const cosLat = Math.cos(lat);
    const n = EQUATORIAL_RADIUS_M / Math.sqrt(1 - E_SQUARED * sinLat * sinLat);
    alt =
      Math.abs(cosLat) > 1e-12
        ? horiz / cosLat - n
        : Math.abs(z) - POLAR_RADIUS_M;
    lat = Math.atan2(z, horiz * (1 - (E_SQUARED * n) / (n + alt)));
  }
  return { lat: lat * RAD_TO_DEG, lng: lng * RAD_TO_DEG, alt };
}

/** Scene-local point (x, y, z) to geodetic lat/lng via `trs` (local to ECEF). */
export function localToLatLng(
  trs: readonly (readonly number[])[],
  x: number,
  y: number,
  z = 0,
): { lat: number; lng: number } {
  const ecef = applyMatrix4(trs, [x, y, z]);
  const { lat, lng } = ecefToLatLngAlt(ecef);
  return { lat, lng };
}

/**
 * Geodetic lat/lng/alt to scene-local point, using the inverse of `trs`
 * (`trsInv` maps ECEF to local).
 */
export function latLngToLocal(
  trsInv: readonly (readonly number[])[],
  lat: number,
  lng: number,
  alt = 0,
): Vec3 {
  return applyMatrix4(trsInv, latLngAltToEcef(lat, lng, alt));
}

/** Smallest lon/lat box enclosing the given scene-local ground points. */
export function boundsOfLocalPoints(
  trs: readonly (readonly number[])[],
  points: readonly (readonly [number, number])[],
): GeoBounds {
  const bounds: GeoBounds = {
    south: Infinity,
    west: Infinity,
    north: -Infinity,
    east: -Infinity,
  };
  for (const [x, y] of points) {
    const { lat, lng } = localToLatLng(trs, x, y, 0);
    bounds.south = Math.min(bounds.south, lat);
    bounds.north = Math.max(bounds.north, lat);
    bounds.west = Math.min(bounds.west, lng);
    bounds.east = Math.max(bounds.east, lng);
  }
  return bounds;
}

/**
 * Scene-local ground corners (x, y) of a lon/lat box, in counter-clockwise
 * order starting at the south-west corner.
 */
export function boxCornersLocal(
  trsInv: readonly (readonly number[])[],
  b: GeoBounds,
): [number, number][] {
  const corners: [number, number][] = [
    [b.south, b.west],
    [b.south, b.east],
    [b.north, b.east],
    [b.north, b.west],
  ];
  return corners.map(([lat, lng]) => {
    const [x, y] = latLngToLocal(trsInv, lat, lng, 0);
    return [x, y];
  });
}

/** True when either span of the box exceeds the OSM ROI limit. */
export function isOsmBboxTooLarge(b: GeoBounds): boolean {
  return (
    b.north - b.south > MAX_OSM_BBOX_SPAN_DEG ||
    b.east - b.west > MAX_OSM_BBOX_SPAN_DEG
  );
}
