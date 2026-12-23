// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { IDENTITY_POSE, type SceneEulerPose } from "./placementTypes";

/** Map / mesh metadata used to decide whether 3D placement can run. */
export type SceneGeometrySpec = {
  id: string;
  name: string;
  mapUrl: string | null;
  scale: number | null;
  isGlb: boolean;
  /** Scene mesh pose (Y-up GLB → first-quadrant Z-up). Identity for 2D maps. */
  meshPose: SceneEulerPose;
  /** Flat map under an applied GLB (hybrid scene); null when there is none. */
  baseMapUrl?: string | null;
  /** Pixels per meter of the hybrid base map. */
  baseScale?: number | null;
  /** GLB layers are placed: the GLB map is their bake, with or without a base map. */
  useGlbMap?: boolean;
};

/** True when the GLB map is the bake of placed layers, which show as their own models. */
export function layersPlacedOverMap(spec: SceneGeometrySpec): boolean {
  return spec.isGlb && spec.useGlbMap === true;
}

function asUrl(value: unknown): string | null {
  if (typeof value !== "string") {
    return null;
  }
  const trimmed = value.trim();
  return trimmed ? trimmed : null;
}

function asPositiveNumber(value: unknown): number | null {
  const n = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(n) || n <= 0) {
    return null;
  }
  return n;
}

/** Default pixels-per-meter when a scene has no scale set. */
export const DEFAULT_MAP_PPM = 100;

/**
 * Convert a map image size + scene scale (pixels per meter) into floor-plane
 * extents in meters. Same convention as the 2D map (`px / scale`).
 */
export function mapPlaneSizeMeters(
  widthPx: number,
  heightPx: number,
  scalePpm: number | null | undefined,
): { widthM: number; heightM: number; ppm: number } {
  const ppm =
    scalePpm != null && Number.isFinite(scalePpm) && scalePpm > 0
      ? scalePpm
      : DEFAULT_MAP_PPM;
  const w = Math.max(widthPx, 1);
  const h = Math.max(heightPx, 1);
  return { widthM: w / ppm, heightM: h / ppm, ppm };
}

/** World extent of a 2D map plane: it spans (0, 0) to (widthM, heightM). */
export type MapExtent = { widthM: number; heightM: number };

/** Slack around the map edge before a tracked object is hidden. */
export const MAP_BOUNDS_MARGIN_M = 1;

/**
 * True when (x, y) lies on the map plane grown by `margin` meters (edges
 * inclusive). A null extent (GLB map, no map) means bounds are undefined, so
 * nothing is filtered.
 */
export function isInsideMapBounds(
  x: number,
  y: number,
  extent: MapExtent | null | undefined,
  margin = 0,
): boolean {
  if (!extent) {
    return true;
  }
  const m = Math.max(margin, 0);
  return (
    x >= -m && x <= extent.widthM + m && y >= -m && y <= extent.heightM + m
  );
}

/**
 * Pixel size to upload for an image so neither side exceeds `maxSize`
 * (aspect kept). `scale` is 1 when no downscale is needed.
 */
export function fitTextureSize(
  width: number,
  height: number,
  maxSize: number | null | undefined,
): { width: number; height: number; scale: number } {
  const longest = Math.max(width, height);
  if (
    maxSize == null ||
    !Number.isFinite(maxSize) ||
    maxSize <= 0 ||
    longest <= maxSize
  ) {
    return { width, height, scale: 1 };
  }
  const scale = maxSize / longest;
  return {
    width: Math.max(1, Math.floor(width * scale)),
    height: Math.max(1, Math.floor(height * scale)),
    scale,
  };
}

/**
 * True when two map URLs resolve to the same resource (the bootstrap carries a
 * relative `/media/...` path where REST may return an absolute one).
 */
export function isSameMapUrl(
  a: string | null,
  b: string | null,
  base = typeof location !== "undefined" ? location.href : "http://localhost/",
): boolean {
  if (!a || !b) {
    return false;
  }
  try {
    return new URL(a, base).href === new URL(b, base).href;
  } catch {
    return a === b;
  }
}

export function isGlbUrl(url: string | null): boolean {
  if (!url) {
    return false;
  }
  const path = url.split("?")[0].toLowerCase();
  return path.endsWith(".glb") || path.endsWith(".gltf");
}

/** Same map URL with a reload counter so the browser refetches a replaced file. */
export function withCacheBust(
  url: string | null,
  token: number,
): string | null {
  if (!url || token <= 0) {
    return url;
  }
  return `${url}${url.includes("?") ? "&" : "?"}v=${token}`;
}

function asFiniteNumber(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) {
    return value;
  }
  if (typeof value === "string" && value.trim() !== "") {
    const parsed = Number(value);
    if (Number.isFinite(parsed)) {
      return parsed;
    }
  }
  return null;
}

function asVec3(
  primary: unknown,
  fallbacks: [unknown, unknown, unknown],
  defaults: [number, number, number],
): [number, number, number] {
  const fromArray = Array.isArray(primary)
    ? [
        asFiniteNumber(primary[0]),
        asFiniteNumber(primary[1]),
        asFiniteNumber(primary[2]),
      ]
    : [null, null, null];
  return [
    fromArray[0] ?? asFiniteNumber(fallbacks[0]) ?? defaults[0],
    fromArray[1] ?? asFiniteNumber(fallbacks[1]) ?? defaults[1],
    fromArray[2] ?? asFiniteNumber(fallbacks[2]) ?? defaults[2],
  ];
}

/** Mesh TRS that orients a GLB into scene-local meters (same as the 3D viewer). */
export function meshPoseFromRest(
  payload: Record<string, unknown>,
): SceneEulerPose {
  return {
    translation: asVec3(
      payload.mesh_translation,
      [payload.translation_x, payload.translation_y, payload.translation_z],
      IDENTITY_POSE.translation,
    ),
    rotation: asVec3(
      payload.mesh_rotation,
      [payload.rotation_x, payload.rotation_y, payload.rotation_z],
      IDENTITY_POSE.rotation,
    ),
    scale: asVec3(
      payload.mesh_scale,
      [payload.scale_x, payload.scale_y, payload.scale_z],
      IDENTITY_POSE.scale,
    ),
  };
}

export function sceneGeometryFromRest(
  payload: Record<string, unknown>,
): SceneGeometrySpec {
  const mapUrl = asUrl(payload.map) || asUrl(payload.mapUrl);
  const isGlb = isGlbUrl(mapUrl);
  // The server keeps a base map only while a GLB is placed over it.
  const baseMapUrl = isGlb ? asUrl(payload.base_map) : null;
  return {
    id: String(payload.uid || payload.id || ""),
    name: String(payload.name || ""),
    mapUrl,
    scale: asPositiveNumber(payload.scale),
    isGlb,
    meshPose: isGlb ? meshPoseFromRest(payload) : { ...IDENTITY_POSE },
    baseMapUrl,
    baseScale: baseMapUrl ? asPositiveNumber(payload.base_scale) : null,
    useGlbMap: isGlb && payload.use_glb_map === true,
  };
}

export function sceneHasPlaceableGeometry(spec: SceneGeometrySpec): boolean {
  return Boolean(spec.mapUrl);
}
