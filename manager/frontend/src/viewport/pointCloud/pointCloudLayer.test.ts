// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { Group, Points, Vector3 } from "three";
import { describe, expect, it } from "vitest";
import { FLAT_POINT_CLOUD_COLOR } from "./colors";
import { attachPointCloudLayer } from "./pointCloudLayer";

function frame(points: number[], intensities: number[] | null = null) {
  return {
    positions: new Float32Array(points),
    intensities: intensities ? new Float32Array(intensities) : null,
    count: points.length / 3,
  };
}

describe("attachPointCloudLayer", () => {
  it("creates one Points per id and reuses its geometry", () => {
    const root = new Group();
    const layer = attachPointCloudLayer({ pointCloudRoot: root });
    layer.update("a", frame([1, 2, 3, 4, 5, 6]));
    expect(root.children).toHaveLength(1);
    const pts = root.children[0] as Points;
    const geometry = pts.geometry;
    expect(geometry.drawRange.count).toBe(2);
    layer.update("a", frame([1, 1, 1]));
    expect(root.children).toHaveLength(1);
    expect(pts.geometry).toBe(geometry);
    expect(geometry.drawRange.count).toBe(1);
    layer.update("b", frame([0, 0, 0]));
    expect(layer.ids().sort()).toEqual(["a", "b"]);
  });

  it("uses vertex colors only for intensity frames", () => {
    const root = new Group();
    const layer = attachPointCloudLayer({ pointCloudRoot: root });
    layer.update("a", frame([0, 0, 0, 1, 1, 1], [0, 1]));
    const pts = root.children[0] as Points;
    const mat = pts.material as import("three").PointsMaterial;
    expect(mat.vertexColors).toBe(true);
    expect(pts.geometry.getAttribute("color")).toBeDefined();
    layer.update("a", frame([0, 0, 0]));
    expect(mat.vertexColors).toBe(false);
    expect(mat.color.getHex()).toBe(FLAT_POINT_CLOUD_COLOR);
    expect(pts.geometry.getAttribute("color")).toBeUndefined();
  });

  it("places rig-local points under the camera pose", () => {
    const root = new Group();
    const layer = attachPointCloudLayer({ pointCloudRoot: root });
    // Point 1 m down the lens axis (-Z in the rig frame).
    layer.update("a", frame([0, 0, -1]));
    layer.setPose("a", [5, 0, 3], [90, 0, 0]);
    const pts = root.children[0] as Points;
    pts.updateWorldMatrix(true, false);
    const p = new Vector3(0, 0, -1).applyMatrix4(pts.matrixWorld);
    expect(p.x).toBeCloseTo(5);
    expect(p.y).toBeCloseTo(1);
    expect(p.z).toBeCloseTo(3);
  });

  it("applies style and visibility, then removes and disposes", () => {
    const root = new Group();
    const layer = attachPointCloudLayer({ pointCloudRoot: root });
    layer.setStyle("a", { opacity: 0.4, size: 0.2 });
    layer.setVisible("a", false);
    const pts = root.children[0] as Points;
    const mat = pts.material as import("three").PointsMaterial;
    expect(mat.opacity).toBe(0.4);
    expect(mat.size).toBe(0.2);
    expect(mat.transparent).toBe(true);
    expect(mat.depthWrite).toBe(false);
    expect(mat.sizeAttenuation).toBe(true);
    expect(pts.visible).toBe(false);
    layer.remove("a");
    expect(root.children).toHaveLength(0);
    expect(layer.has("a")).toBe(false);
    layer.update("b", frame([0, 0, 0]));
    layer.dispose();
    expect(root.children).toHaveLength(0);
  });
});
