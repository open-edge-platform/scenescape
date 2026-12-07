// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import {
  BufferAttribute,
  BufferGeometry,
  Euler,
  MathUtils,
  Points,
  PointsMaterial,
  type Group,
} from "three";
import {
  FLAT_POINT_CLOUD_COLOR,
  createIntensityRange,
  intensityToColors,
  type IntensityRange,
} from "./colors";
import type { PointCloudFrame } from "./decode";

export interface PointCloudStyle {
  opacity: number;
  size: number;
}

export interface PointCloudLayer {
  /** Replace the cloud for `id` with a rig-local frame (creates on demand). */
  update: (id: string, frame: PointCloudFrame) => void;
  /** Place the cloud at the camera rig pose (position m, XYZ euler degrees). */
  setPose: (
    id: string,
    position: readonly [number, number, number],
    rotationDeg: readonly [number, number, number],
  ) => void;
  setStyle: (id: string, style: PointCloudStyle) => void;
  setVisible: (id: string, visible: boolean) => void;
  has: (id: string) => boolean;
  ids: () => string[];
  remove: (id: string) => void;
  dispose: () => void;
}

interface CloudEntry {
  points: Points<BufferGeometry, PointsMaterial>;
  position: BufferAttribute;
  color: BufferAttribute | null;
  range: IntensityRange;
  poseKey: string;
}

const MIN_POINT_CAPACITY = 4096;

function grownCapacity(needed: number): number {
  // Headroom so varying frame sizes do not reallocate every update.
  return Math.ceil(Math.max(needed, MIN_POINT_CAPACITY) * 1.25);
}

/**
 * One THREE.Points per point-cloud camera under `pointCloudRoot`. Geometry
 * holds rig-local points; the Points object carries the rig pose, so pose
 * edits never re-transform the buffer. Buffers and materials are reused
 * across frames to avoid flicker and GC churn.
 */
export function attachPointCloudLayer(world: {
  pointCloudRoot: Group;
}): PointCloudLayer {
  const root = world.pointCloudRoot;
  const clouds = new Map<string, CloudEntry>();

  const ensure = (id: string): CloudEntry => {
    let entry = clouds.get(id);
    if (entry) {
      return entry;
    }
    const geometry = new BufferGeometry();
    const position = new BufferAttribute(
      new Float32Array(grownCapacity(0) * 3),
      3,
    );
    geometry.setAttribute("position", position);
    geometry.setDrawRange(0, 0);
    const material = new PointsMaterial({
      size: 0.12,
      sizeAttenuation: true,
      transparent: true,
      opacity: 0.85,
      vertexColors: false,
      color: FLAT_POINT_CLOUD_COLOR,
      depthWrite: false,
    });
    const points = new Points(geometry, material);
    points.name = `pointcloud-${id}`;
    points.frustumCulled = false;
    points.userData.pointCloudId = id;
    root.add(points);
    entry = {
      points,
      position,
      color: null,
      range: createIntensityRange(),
      poseKey: "",
    };
    clouds.set(id, entry);
    return entry;
  };

  const update = (id: string, frame: PointCloudFrame) => {
    const count = Math.min(frame.count, Math.floor(frame.positions.length / 3));
    if (count <= 0) {
      return;
    }
    const entry = ensure(id);
    const geometry = entry.points.geometry;
    const material = entry.points.material;

    if (entry.position.array.length < count * 3) {
      entry.position = new BufferAttribute(
        new Float32Array(grownCapacity(count) * 3),
        3,
      );
      geometry.setAttribute("position", entry.position);
    }
    (entry.position.array as Float32Array).set(
      frame.positions.subarray(0, count * 3),
    );
    entry.position.needsUpdate = true;

    const intensities = frame.intensities;
    if (intensities) {
      if (!entry.color || entry.color.array.length < count * 3) {
        entry.color = new BufferAttribute(
          new Float32Array(grownCapacity(count) * 3),
          3,
        );
        geometry.setAttribute("color", entry.color);
      }
      intensityToColors(
        intensities,
        entry.range,
        count,
        entry.color.array as Float32Array,
      );
      entry.color.needsUpdate = true;
    } else if (entry.color) {
      geometry.deleteAttribute("color");
      entry.color = null;
      entry.range = createIntensityRange();
    }

    const useVertexColors = Boolean(intensities);
    if (material.vertexColors !== useVertexColors) {
      material.vertexColors = useVertexColors;
      material.color.setHex(
        useVertexColors ? 0xffffff : FLAT_POINT_CLOUD_COLOR,
      );
      material.needsUpdate = true;
    }
    geometry.setDrawRange(0, count);
  };

  const setPose: PointCloudLayer["setPose"] = (id, position, rotationDeg) => {
    const entry = ensure(id);
    const key = `${position.join(",")}|${rotationDeg.join(",")}`;
    if (entry.poseKey === key) {
      return;
    }
    entry.poseKey = key;
    entry.points.position.set(position[0], position[1], position[2]);
    entry.points.quaternion.setFromEuler(
      new Euler(
        MathUtils.degToRad(rotationDeg[0]),
        MathUtils.degToRad(rotationDeg[1]),
        MathUtils.degToRad(rotationDeg[2]),
        "XYZ",
      ),
    );
  };

  const setStyle = (id: string, style: PointCloudStyle) => {
    const material = ensure(id).points.material;
    material.opacity = Math.min(1, Math.max(0, style.opacity));
    material.size = Math.max(0, style.size);
  };

  const setVisible = (id: string, visible: boolean) => {
    ensure(id).points.visible = visible;
  };

  const remove = (id: string) => {
    const entry = clouds.get(id);
    if (!entry) {
      return;
    }
    root.remove(entry.points);
    entry.points.geometry.dispose();
    entry.points.material.dispose();
    clouds.delete(id);
  };

  return {
    update,
    setPose,
    setStyle,
    setVisible,
    has: (id) => clouds.has(id),
    ids: () => [...clouds.keys()],
    remove,
    dispose: () => {
      for (const id of [...clouds.keys()]) {
        remove(id);
      }
    },
  };
}
