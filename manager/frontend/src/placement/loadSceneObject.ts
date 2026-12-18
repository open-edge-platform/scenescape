// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import {
  DoubleSide,
  Group,
  LinearFilter,
  LinearMipmapLinearFilter,
  Mesh,
  MeshBasicMaterial,
  MeshStandardMaterial,
  Object3D,
  PlaneGeometry,
  SRGBColorSpace,
  Texture,
} from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { applyScenePoseToObject } from "./poseThree";
import {
  fitTextureSize,
  mapPlaneSizeMeters,
  type MapExtent,
  type SceneGeometrySpec,
} from "./sceneGeometry";

/** Anisotropic filtering past this gives little for a flat floor plan. */
const MAX_ANISOTROPY_CAP = 8;

export type SceneObjectLoadOptions = {
  /** In-flight download of `spec.mapUrl`; avoids a second request for the map. */
  image?: Promise<HTMLImageElement>;
  /** GPU limits from the renderer (`capabilities`); omitted in placement. */
  maxAnisotropy?: number;
  maxTextureSize?: number;
};

/** Download a map image once; size and texture are both built from it. */
export function loadMapImage(url: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.crossOrigin = "anonymous";
    image.onload = () => resolve(image);
    image.onerror = () => {
      reject(new Error(`Failed to load scene map image: ${url}`));
    };
    image.src = url;
  });
}

function buildMapTexture(
  image: HTMLImageElement,
  options: SceneObjectLoadOptions,
): Texture {
  const fit = fitTextureSize(
    image.naturalWidth,
    image.naturalHeight,
    options.maxTextureSize,
  );
  let source: HTMLImageElement | HTMLCanvasElement = image;
  if (fit.scale < 1) {
    const canvas = document.createElement("canvas");
    canvas.width = fit.width;
    canvas.height = fit.height;
    const ctx = canvas.getContext("2d");
    if (ctx) {
      ctx.drawImage(image, 0, 0, fit.width, fit.height);
      source = canvas;
    }
  }
  const texture = new Texture(source);
  texture.colorSpace = SRGBColorSpace;
  texture.generateMipmaps = true;
  texture.minFilter = LinearMipmapLinearFilter;
  texture.magFilter = LinearFilter;
  texture.anisotropy = Math.max(
    1,
    Math.min(options.maxAnisotropy ?? 1, MAX_ANISOTROPY_CAP),
  );
  texture.needsUpdate = true;
  return texture;
}

/** World extent of a loaded 2D map plane, or null for GLB / other objects. */
export function getMapExtent(object: Object3D | null): MapExtent | null {
  const extent = object?.userData?.mapExtent as MapExtent | undefined;
  return extent ? { widthM: extent.widthM, heightM: extent.heightM } : null;
}

async function loadMapPlane(
  spec: SceneGeometrySpec,
  color: number,
  options: SceneObjectLoadOptions,
): Promise<Object3D> {
  if (!spec.mapUrl) {
    throw new Error("Scene has no map image");
  }
  const image = await (options.image ?? loadMapImage(spec.mapUrl));
  // Scene settings "Scale (px per meter)" → world meters on the Z-up floor.
  const { widthM, heightM } = mapPlaneSizeMeters(
    image.naturalWidth,
    image.naturalHeight,
    spec.scale,
  );
  const material = new MeshBasicMaterial({
    map: buildMapTexture(image, options),
    side: DoubleSide,
    transparent: true,
    opacity: 0.92,
    color,
    // Sit behind coplanar GLB floors at any distance; a geometric gap z-fights when far away.
    polygonOffset: true,
    polygonOffsetFactor: 1,
    polygonOffsetUnits: 1,
  });
  const mesh = new Mesh(new PlaneGeometry(widthM, heightM), material);
  mesh.position.set(widthM / 2, heightM / 2, 0);
  mesh.name = spec.name || "scene-map";
  const root = new Group();
  root.name = spec.id || spec.name || "scene";
  root.userData.mapExtent = { widthM, heightM } satisfies MapExtent;
  root.add(mesh);
  return root;
}

/**
 * Apply the scene's mesh TRS on a holder so GLB vertices sit in scene-local
 * meters. The holder is a child of the child-link Object3D, so this pose is
 * not written into the stored child→parent Euler.
 */
export function attachSceneMeshPose(
  object: Object3D,
  spec: SceneGeometrySpec,
): Object3D {
  if (!spec.isGlb) {
    return object;
  }
  const holder = new Group();
  holder.name = `${object.name || spec.name || "scene"}-mesh`;
  holder.add(object);
  applyScenePoseToObject(holder, spec.meshPose);
  return holder;
}

async function loadGlb(spec: SceneGeometrySpec): Promise<Object3D> {
  if (!spec.mapUrl) {
    throw new Error("Scene has no GLB map");
  }
  const loader = new GLTFLoader();
  const gltf = await loader.loadAsync(spec.mapUrl);
  const root = gltf.scene;
  root.name = spec.id || spec.name || "scene-glb";
  setMapSeeThrough(root, true);
  return attachSceneMeshPose(root, spec);
}

/** Slightly see-through GLB maps show the base map beneath; the viewport makes them opaque while editing. */
const SEE_THROUGH_OPACITY = 0.95;

export function setMapSeeThrough(root: Object3D, seeThrough: boolean): void {
  root.traverse((child) => {
    const mesh = child as Mesh;
    if (!mesh.isMesh || !(mesh.material instanceof MeshStandardMaterial)) {
      return;
    }
    const material = mesh.material;
    material.userData.authored ??= {
      transparent: material.transparent,
      opacity: material.opacity,
    };
    const authored = material.userData.authored as {
      transparent: boolean;
      opacity: number;
    };
    material.transparent = seeThrough ? true : authored.transparent;
    material.opacity = seeThrough
      ? Math.min(authored.opacity, SEE_THROUGH_OPACITY)
      : authored.opacity;
  });
}

/** Load a scene map as a textured XY plane (Z-up floor) or a GLB mesh. */
export async function loadSceneObject(
  spec: SceneGeometrySpec,
  tint = 0xffffff,
  options: SceneObjectLoadOptions = {},
): Promise<Object3D> {
  if (!spec.mapUrl) {
    throw new Error(`Scene ${spec.name || spec.id} has no map or mesh`);
  }
  if (spec.isGlb) {
    return loadGlb(spec);
  }
  return loadMapPlane(spec, tint, options);
}
