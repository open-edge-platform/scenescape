// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/** Match sscape.js meter ↔ pixel conventions. */

/**
 * World coordinates (meters) of the 2D map image's bottom-left corner; GLB-derived
 * maps are not anchored at (0, 0). Set once per page from the scene bootstrap.
 */
let mapOrigin: [number, number] = [0, 0];

export function setMapOrigin(origin: ReadonlyArray<unknown> | null | undefined) {
  const [x, y] = origin ?? [];
  mapOrigin = [
    Number.isFinite(Number(x)) ? Number(x) : 0,
    Number.isFinite(Number(y)) ? Number(y) : 0,
  ];
}

export function getMapOrigin(): [number, number] {
  return mapOrigin;
}

export function pixelsToMeters(
  px: number,
  py: number,
  scale: number,
  sceneYMax: number,
): [number, number] {
  return [px / scale + mapOrigin[0], (sceneYMax - py) / scale + mapOrigin[1]];
}

export function metersToPixels(
  mx: number,
  my: number,
  scale: number,
  sceneYMax: number,
): [number, number] {
  return [
    (mx - mapOrigin[0]) * scale,
    sceneYMax - (my - mapOrigin[1]) * scale,
  ];
}

export function readMapScale(): number {
  const el = document.getElementById("scale") as HTMLInputElement | null;
  const n = Number(el?.value || el?.textContent || "100");
  return Number.isFinite(n) && n > 0 ? n : 100;
}

export function readSceneYMax(fallback = 1000): number {
  const img = document.querySelector("#svgout image, #map img") as
    SVGImageElement | HTMLImageElement | null;
  if (img && "height" in img && typeof img.height === "object") {
    const h = Number((img as SVGImageElement).getAttribute("height"));
    if (Number.isFinite(h) && h > 0) {
      return h;
    }
  }
  if (img && "naturalHeight" in img && img.naturalHeight > 0) {
    return img.naturalHeight;
  }
  return fallback;
}
