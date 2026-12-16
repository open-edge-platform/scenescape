// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import {
  Box3,
  BufferGeometry,
  Group,
  LineBasicMaterial,
  LineLoop,
  Material,
  Mesh,
  MeshBasicMaterial,
  Object3D,
  SphereGeometry,
  Texture,
  Vector3,
} from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { invertMatrix4, latLngToLocal, localToLatLng } from "../lib/geoCoords";
import { normalizeHeading } from "../lib/glbAlignment";
import type { GlbAnchor } from "../lib/glbApi";
import type { EntityNodes } from "./entities";
import { getViewportState } from "./store";
import type { GlbLayerEntity } from "./types";

/** Uploaded GLBs are Y-up; Scene.DEFAULT_MESH_ROTATION stands them up into the Z-up scene. */
const UPRIGHT_ROTATION_X_RAD = Math.PI / 2;
/** Just above the flat map so the footprint is never hidden by it. */
const OVERLAY_Z_M = 0.1;
const UNPLACED_COLOR = 0xff9f0a;
const PLACED_COLOR = 0x30d158;
const SELECTED_COLOR = 0x0a84ff;
/** Degrees of latitude used to find where north points in the scene frame. */
const NORTH_PROBE_DEG = 1e-4;
/** Opacity of the selected layer while Move or Rotate is active, so the map shows through. */
const MOVING_OPACITY = 0.6;

export type GlbGroundPlacement = {
  /** Footprint centre in scene meters. */
  x: number;
  y: number;
  /** Rotation about +Z (radians) that turns an axis-aligned footprint onto the heading. */
  rotationZ: number;
};

/** Scene-frame centre and rotation of a layer; heading is clockwise from true north. */
export function glbGroundPlacement(
  trsInv: readonly (readonly number[])[],
  anchor: GlbAnchor,
): GlbGroundPlacement {
  const [x, y] = latLngToLocal(trsInv, anchor.lat, anchor.lng, 0);
  const [nx, ny] = latLngToLocal(
    trsInv,
    anchor.lat + NORTH_PROBE_DEG,
    anchor.lng,
    0,
  );
  const northAngle = Math.atan2(ny - y, nx - x);
  const heading = (anchor.heading_deg * Math.PI) / 180;
  // The footprint's +Y axis points along the heading; its +X is 90 degrees clockwise of that.
  return { x, y, rotationZ: northAngle - heading - Math.PI / 2 };
}

/** Anchor for a footprint dragged to scene position (x, y) and rotated to rotationZ. */
export function glbAnchorFromGround(
  trs: readonly (readonly number[])[],
  x: number,
  y: number,
  rotationZ: number,
): GlbAnchor | null {
  const inv = invertMatrix4(trs);
  if (!inv) {
    return null;
  }
  const { lat, lng } = localToLatLng(trs, x, y, 0);
  const unrotated = glbGroundPlacement(inv, { lat, lng, heading_deg: 0 });
  const headingDeg = ((unrotated.rotationZ - rotationZ) * 180) / Math.PI;
  return {
    lat: Number(lat.toFixed(7)),
    lng: Number(lng.toFixed(7)),
    heading_deg: Number(normalizeHeading(headingDeg).toFixed(1)),
  };
}

/**
 * Load a layer file Y-up, stand it upright into the Z-up scene frame and centre its footprint on
 * the origin with its lowest point at z = 0, the same pose the server gives a placed layer.
 */
async function loadUprightModel(url: string): Promise<Object3D> {
  const gltf = await new GLTFLoader().loadAsync(url);
  const upright = new Group();
  upright.rotation.x = UPRIGHT_ROTATION_X_RAD;
  upright.add(gltf.scene);
  upright.updateMatrixWorld(true);
  const box = new Box3().setFromObject(upright);
  const centre = box.getCenter(new Vector3());
  upright.position.set(-centre.x, -centre.y, -box.min.z);
  const root = new Group();
  root.add(upright);
  return root;
}

function disposeModel(root: Object3D): void {
  root.traverse((o) => {
    const mesh = o as Mesh;
    mesh.geometry?.dispose();
    const materials = Array.isArray(mesh.material)
      ? mesh.material
      : mesh.material
        ? [mesh.material]
        : [];
    for (const material of materials) {
      for (const value of Object.values(material)) {
        if (value instanceof Texture) {
          value.dispose();
        }
      }
      material.dispose();
    }
  });
}

/** Loaded models, shared by every rebuild of a layer; dropped when the scene map reloads. */
let modelCache = new Map<string, Promise<Object3D>>();
let modelCacheToken = 0;

function cachedModel(url: string): Promise<Object3D> {
  const token = getViewportState().mapReloadToken;
  if (token !== modelCacheToken) {
    for (const model of modelCache.values()) {
      void model.then(disposeModel, () => undefined);
    }
    modelCache = new Map();
    modelCacheToken = token;
  }
  let model = modelCache.get(url);
  if (!model) {
    model = loadUprightModel(url);
    modelCache.set(url, model);
  }
  return model;
}

/**
 * Viewport nodes for a GLB layer. The group sits at the anchor and is the gizmo target, so Move and
 * Rotate edit the anchor. The layer always shows its own model; the baked scene map is hidden.
 */
export function buildGlbLayer(e: GlbLayerEntity): EntityNodes | null {
  const trs = getViewportState().geoTrs;
  const inv = trs ? invertMatrix4(trs) : null;
  if (!inv) {
    return null;
  }
  const group = new Group();
  group.name = `glb-layer-${e.layerId}`;
  group.userData.entityId = e.id;
  const labelPos = new Vector3();
  let disposed = false;

  const place = (anchor: GlbAnchor) => {
    const { x, y, rotationZ } = glbGroundPlacement(inv, anchor);
    group.position.set(x, y, OVERLAY_Z_M);
    group.rotation.set(0, 0, rotationZ);
    labelPos.set(x, y, OVERLAY_Z_M + 0.5);
  };
  place(e.anchor);

  // Per-layer material copies, so fading one layer does not touch the cached model.
  const ownMaterials: { m: Material; transparent: boolean; opacity: number }[] =
    [];
  let translucent = false;
  const applyOpacity = () => {
    for (const o of ownMaterials) {
      o.m.transparent = translucent || o.transparent;
      o.m.opacity = translucent ? o.opacity * MOVING_OPACITY : o.opacity;
      o.m.needsUpdate = true;
    }
  };

  cachedModel(e.downloadUrl).then(
    (model) => {
      if (disposed) {
        return;
      }
      const copy = model.clone(true);
      copy.traverse((o) => {
        const mesh = o as Mesh;
        if (!mesh.material) {
          return;
        }
        const own = Array.isArray(mesh.material)
          ? mesh.material.map((m) => m.clone())
          : mesh.material.clone();
        mesh.material = own;
        for (const m of Array.isArray(own) ? own : [own]) {
          ownMaterials.push({
            m,
            transparent: m.transparent,
            opacity: m.opacity,
          });
        }
      });
      group.add(copy);
      applyOpacity();
    },
    (err) => console.warn("GLB layer model unavailable", err),
  );

  const hw = e.footprint.width / 2;
  const hh = e.footprint.height / 2;
  const material = new LineBasicMaterial({
    color: e.placed ? PLACED_COLOR : UNPLACED_COLOR,
    depthTest: false,
  });
  const outline = new LineLoop(
    new BufferGeometry().setFromPoints([
      new Vector3(-hw, -hh, 0),
      new Vector3(hw, -hh, 0),
      new Vector3(hw, hh, 0),
      new Vector3(-hw, hh, 0),
    ]),
    material,
  );
  outline.renderOrder = 5;
  group.add(outline);

  // Select tool: a handle at the layer centre; clicking it switches to Move for this layer.
  const nodeRadius = Math.min(
    Math.max(Math.max(e.footprint.width, e.footprint.height) * 0.03, 1),
    6,
  );
  const nodeMaterial = new MeshBasicMaterial({
    color: SELECTED_COLOR,
    depthTest: false,
  });
  const node = new Mesh(new SphereGeometry(nodeRadius, 16, 12), nodeMaterial);
  node.position.z = nodeRadius;
  node.renderOrder = 6;
  node.visible = false;
  node.userData.glbNode = true;
  group.add(node);

  return {
    group,
    gizmoTarget: group,
    labelPos,
    setSelected: (on) => {
      material.color.setHex(
        on ? SELECTED_COLOR : e.placed ? PLACED_COLOR : UNPLACED_COLOR,
      );
      const tool = getViewportState().activeTool;
      node.visible = on && tool === "select";
      translucent = on && (tool === "move" || tool === "rotate");
      applyOpacity();
    },
    applyPose: (ent) => {
      if (ent.type === "glb") {
        place(ent.anchor);
      }
    },
    dispose: () => {
      disposed = true;
      // Geometry and textures belong to the cache; only the material copies are ours.
      for (const o of ownMaterials) {
        o.m.dispose();
      }
      outline.geometry.dispose();
      material.dispose();
      node.geometry.dispose();
      nodeMaterial.dispose();
    },
  };
}
