// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import {
  fitTextureSize,
  isGlbUrl,
  isInsideMapBounds,
  isSameMapUrl,
  layersPlacedOverMap,
  mapPlaneSizeMeters,
  sceneGeometryFromRest,
  sceneHasPlaceableGeometry,
  withCacheBust,
} from "./sceneGeometry";

describe("withCacheBust", () => {
  it("leaves the URL alone until a reload was requested", () => {
    expect(withCacheBust("/media/a.glb", 0)).toBe("/media/a.glb");
    expect(withCacheBust(null, 3)).toBeNull();
  });

  it("adds a version query, keeping an existing query", () => {
    expect(withCacheBust("/media/a.glb", 2)).toBe("/media/a.glb?v=2");
    expect(withCacheBust("/media/a.glb?x=1", 2)).toBe("/media/a.glb?x=1&v=2");
    expect(isGlbUrl(withCacheBust("/media/a.glb", 2))).toBe(true);
  });
});

describe("isInsideMapBounds", () => {
  const extent = { widthM: 10, heightM: 5 };

  it("accepts points inside the plane", () => {
    expect(isInsideMapBounds(5, 2.5, extent, 0)).toBe(true);
  });

  it("treats the plane edge and the margin edge as inside", () => {
    expect(isInsideMapBounds(0, 0, extent, 0)).toBe(true);
    expect(isInsideMapBounds(10, 5, extent, 0)).toBe(true);
    expect(isInsideMapBounds(-1, 6, extent, 1)).toBe(true);
    expect(isInsideMapBounds(11, -1, extent, 1)).toBe(true);
  });

  it("rejects points beyond the plane plus margin", () => {
    expect(isInsideMapBounds(10.01, 2, extent, 0)).toBe(false);
    expect(isInsideMapBounds(-0.01, 2, extent, 0)).toBe(false);
    expect(isInsideMapBounds(5, 6.01, extent, 1)).toBe(false);
    expect(isInsideMapBounds(-1.01, 2, extent, 1)).toBe(false);
  });

  it("does not filter when the extent is null", () => {
    expect(isInsideMapBounds(1e6, -1e6, null, 1)).toBe(true);
    expect(isInsideMapBounds(0, 0, undefined)).toBe(true);
  });

  it("ignores a negative margin", () => {
    expect(isInsideMapBounds(-0.5, 1, extent, -2)).toBe(false);
  });
});

describe("isSameMapUrl", () => {
  const base = "https://web.example/scene/1/";

  it("matches a relative path against its absolute form", () => {
    expect(
      isSameMapUrl("/media/a.png", "https://web.example/media/a.png", base),
    ).toBe(true);
  });

  it("distinguishes different files and cache-bust queries", () => {
    expect(isSameMapUrl("/media/a.png", "/media/b.png", base)).toBe(false);
    expect(isSameMapUrl("/media/a.png", "/media/a.png?v=2", base)).toBe(false);
  });

  it("is false when either side is missing", () => {
    expect(isSameMapUrl(null, "/media/a.png", base)).toBe(false);
    expect(isSameMapUrl("/media/a.png", null, base)).toBe(false);
  });
});

describe("fitTextureSize", () => {
  it("keeps images that already fit", () => {
    expect(fitTextureSize(1280, 1280, 4096)).toEqual({
      width: 1280,
      height: 1280,
      scale: 1,
    });
  });

  it("downscales the longest side to the limit, keeping aspect", () => {
    const fit = fitTextureSize(8192, 4096, 4096);
    expect(fit.width).toBe(4096);
    expect(fit.height).toBe(2048);
    expect(fit.scale).toBe(0.5);
  });

  it("leaves the size alone when the limit is unknown or invalid", () => {
    expect(fitTextureSize(9000, 100, null).scale).toBe(1);
    expect(fitTextureSize(9000, 100, 0).scale).toBe(1);
    expect(fitTextureSize(9000, 100, Number.NaN).scale).toBe(1);
  });
});

describe("sceneGeometry", () => {
  it("converts pixels-per-meter scale into floor meters", () => {
    // Queuing demo: 1200×1140 px at 157 px/m → ~7.64 × 7.26 m.
    const size = mapPlaneSizeMeters(1200, 1140, 157);
    expect(size.ppm).toBe(157);
    expect(size.widthM).toBeCloseTo(1200 / 157, 6);
    expect(size.heightM).toBeCloseTo(1140 / 157, 6);
    const fallback = mapPlaneSizeMeters(900, 643, null);
    expect(fallback.ppm).toBe(100);
    expect(fallback.widthM).toBe(9);
  });

  it("parses a map image and pixels-per-meter scale", () => {
    const spec = sceneGeometryFromRest({
      uid: "abc",
      name: "Hall",
      map: "/media/maps/hall.png",
      scale: 100,
    });
    expect(spec.mapUrl).toBe("/media/maps/hall.png");
    expect(spec.scale).toBe(100);
    expect(spec.isGlb).toBe(false);
    expect(spec.meshPose).toEqual({
      translation: [0, 0, 0],
      rotation: [0, 0, 0],
      scale: [1, 1, 1],
    });
    expect(sceneHasPlaceableGeometry(spec)).toBe(true);
  });

  it("detects GLB maps", () => {
    expect(isGlbUrl("/media/maps/campus.glb")).toBe(true);
    expect(isGlbUrl("/media/maps/campus.glb?v=2")).toBe(true);
    expect(isGlbUrl("/media/maps/floor.png")).toBe(false);
    const spec = sceneGeometryFromRest({
      id: "1",
      map: "/media/maps/campus.glb",
      scale: 1,
    });
    expect(spec.isGlb).toBe(true);
  });

  it("keeps the flat base map only under a GLB map", () => {
    const hybrid = sceneGeometryFromRest({
      map: "/media/maps/campus.glb",
      base_map: "/media/maps/base_campus.png",
      base_scale: 50,
    });
    expect(hybrid.baseMapUrl).toBe("/media/maps/base_campus.png");
    expect(hybrid.baseScale).toBe(50);

    const plain = sceneGeometryFromRest({
      map: "/media/maps/hall.png",
      base_map: "/media/maps/base_hall.png",
      base_scale: 50,
    });
    expect(plain.baseMapUrl).toBeNull();
    expect(plain.baseScale).toBeNull();
  });

  it("treats placed layers as the GLB map's bake, with or without a base map", () => {
    const migrated = sceneGeometryFromRest({
      map: "/media/maps/legacy.glb",
      use_glb_map: true,
    });
    expect(migrated.baseMapUrl).toBeNull();
    expect(layersPlacedOverMap(migrated)).toBe(true);

    const hybrid = sceneGeometryFromRest({
      map: "/media/maps/campus.glb",
      base_map: "/media/maps/base_campus.png",
      use_glb_map: true,
    });
    expect(layersPlacedOverMap(hybrid)).toBe(true);

    const plainGlb = sceneGeometryFromRest({ map: "/media/maps/campus.glb" });
    expect(layersPlacedOverMap(plainGlb)).toBe(false);

    const flat = sceneGeometryFromRest({
      map: "/media/maps/hall.png",
      use_glb_map: true,
    });
    expect(layersPlacedOverMap(flat)).toBe(false);
  });

  it("reads mesh pose from REST (with scalar fallbacks)", () => {
    const fromArrays = sceneGeometryFromRest({
      map: "/media/maps/campus.glb",
      mesh_translation: [4, 5, 6],
      mesh_rotation: [90, 0, 0],
      mesh_scale: [1, 1, 1],
    });
    expect(fromArrays.meshPose).toEqual({
      translation: [4, 5, 6],
      rotation: [90, 0, 0],
      scale: [1, 1, 1],
    });
    const fromScalars = sceneGeometryFromRest({
      map: "/media/maps/campus.glb",
      rotation_x: 90,
      translation_x: 2,
      translation_y: 3,
      translation_z: 1,
      scale_x: 1,
      scale_y: 1,
      scale_z: 1,
    });
    expect(fromScalars.meshPose.rotation[0]).toBe(90);
    expect(fromScalars.meshPose.translation).toEqual([2, 3, 1]);
  });

  it("treats a missing map as not placeable", () => {
    const spec = sceneGeometryFromRest({ uid: "x", name: "Empty" });
    expect(sceneHasPlaceableGeometry(spec)).toBe(false);
  });
});
