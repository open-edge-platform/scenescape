// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { beforeEach, describe, expect, it, vi } from "vitest";

// The store's history snapshots the geometry model (node env: stub DOM).
vi.stubGlobal("document", { getElementById: () => null });
vi.stubGlobal("window", { dispatchEvent: () => undefined });

import { resetGeometryModel } from "../scene/map/geometryModel";
import {
  DEFAULT_POINT_CLOUD_OPACITY,
  DEFAULT_POINT_CLOUD_SIZE,
  MAX_POINT_CLOUD_SIZE,
  MIN_POINT_CLOUD_SIZE,
  effectivePointCloudOpacity,
  effectiveProjectOpacity,
  pointCloudOpacityOf,
  pointCloudSizeOf,
  useViewportStore,
} from "./store";
import type { CameraEntity, MarkEntity, RegionEntity } from "./types";

const region = (id: string): RegionEntity => ({
  id,
  type: "region",
  name: `Region ${id}`,
  visible: true,
  points: [
    [0, 0],
    [4, 0],
    [4, 3],
    [0, 3],
  ],
  min: [0, 0],
  max: [4, 3],
  height: 2,
  color: "#30d158",
  volumetric: false,
  bufferSize: 0,
  roiType: "",
  osmDerived: false,
  occupancy: { greenMin: 0, yellowMin: 2, redMin: 5, rangeMax: 10 },
});

const mark = (id: string): MarkEntity => ({
  id,
  type: "mark",
  name: id,
  visible: true,
  className: "person",
  color: "#ff0000",
  position: [1, 2, 0],
  heading: 0,
  speed: 0,
});

describe("useViewportStore", () => {
  beforeEach(() => {
    useViewportStore.getState().clearEntities();
    useViewportStore.setState({
      selectedId: null,
      selectedIds: [],
      viewPreset: "persp",
      ortho: false,
      showGrid: true,
      showLabels: true,
      showTrails: true,
      showFrustums: true,
      activeTool: "live",
      editFocus: 0,
    });
  });

  it("upserts entities by id", () => {
    const s = useViewportStore.getState();
    s.upsertEntities([region("a"), region("b")]);
    expect(Object.keys(useViewportStore.getState().entities)).toHaveLength(2);
    s.upsertEntities([{ ...region("a"), name: "Renamed" }]);
    expect(useViewportStore.getState().entities["a"].name).toBe("Renamed");
  });

  it("removes one entity and clears selection", () => {
    const s = useViewportStore.getState();
    s.upsertEntities([region("a"), region("b")]);
    s.select("a");
    s.removeEntity("a");
    const after = useViewportStore.getState();
    expect(after.entities["a"]).toBeUndefined();
    expect(after.selectedId).toBeNull();
  });

  it("batch-removes entities without a struct bump for marks", () => {
    const s = useViewportStore.getState();
    s.upsertEntities([region("a")]);
    s.upsertEntities([mark("m1"), mark("m2")], { fromMarks: true });
    const before = useViewportStore.getState().structVersion;
    s.removeEntities(["m1", "m2"], { fromMarks: true });
    const after = useViewportStore.getState();
    expect(after.entities["m1"]).toBeUndefined();
    expect(after.entities["m2"]).toBeUndefined();
    expect(after.entities["a"]).toBeDefined();
    expect(after.structVersion).toBe(before);
  });

  it("clears and upserts marks in one write", () => {
    const s = useViewportStore.getState();
    s.upsertEntities([mark("m1"), mark("m2")], { fromMarks: true });
    const before = useViewportStore.getState().structVersion;
    let notifications = 0;
    const unsub = useViewportStore.subscribe(() => {
      notifications += 1;
    });
    s.upsertEntities([mark("m3")], {
      fromMarks: true,
      removeIds: ["m1", "m2"],
    });
    unsub();
    const after = useViewportStore.getState();
    expect(after.entities["m1"]).toBeUndefined();
    expect(after.entities["m2"]).toBeUndefined();
    expect(after.entities["m3"]).toBeDefined();
    expect(after.structVersion).toBe(before);
    expect(notifications).toBe(1);
  });

  it("removes entities by type", () => {
    const s = useViewportStore.getState();
    s.upsertEntities([region("a"), region("b")]);
    s.removeEntitiesByType("region");
    expect(Object.keys(useViewportStore.getState().entities)).toHaveLength(0);
  });

  it("does not bump structVersion when clearing marks by type", () => {
    const s = useViewportStore.getState();
    s.upsertEntities([mark("m1"), region("a")]);
    const before = useViewportStore.getState().structVersion;
    s.removeEntitiesByType("mark");
    const after = useViewportStore.getState();
    expect(after.entities["m1"]).toBeUndefined();
    expect(after.entities["a"]).toBeDefined();
    expect(after.structVersion).toBe(before);
  });

  it("toggles overlays", () => {
    const s = useViewportStore.getState();
    expect(s.showGrid).toBe(true);
    s.toggleOverlay("showGrid");
    expect(useViewportStore.getState().showGrid).toBe(false);
  });

  it("projects individual and all posed cameras", () => {
    const s = useViewportStore.getState();
    const cam = (
      id: string,
      posed: boolean,
    ): import("./types").CameraEntity => ({
      id,
      type: "camera",
      name: id,
      visible: true,
      position: [0, 0, 2],
      rotation: [0, 0, 0],
      restRotation: [0, 0, 0],
      posed,
      fov: 60,
      target: [0, 0, 0],
      color: "#0a84ff",
    });
    s.upsertEntities([
      cam("cam-a", true),
      cam("cam-b", true),
      cam("cam-c", false),
    ]);
    s.setProjectCameraEnabled("cam-a", true);
    expect(useViewportStore.getState().projectCameraIds).toEqual(["cam-a"]);
    s.setProjectCameraEnabled("cam-b", true);
    expect(useViewportStore.getState().projectCameraIds).toEqual([
      "cam-a",
      "cam-b",
    ]);
    s.setProjectOpacity("cam-a", 0.4);
    s.setProjectOpacity("cam-b", 0.9);
    expect(useViewportStore.getState().projectOpacityById["cam-a"]).toBe(0.4);
    expect(useViewportStore.getState().projectOpacityById["cam-b"]).toBe(0.9);
    s.setProjectAllCameras(true);
    expect(useViewportStore.getState().projectAllActive).toBe(true);
    expect(useViewportStore.getState().projectCameraIds).toEqual([
      "cam-a",
      "cam-b",
    ]);
    // Project-all override does not overwrite per-camera stored opacities.
    s.setProjectAllOpacity(0.55);
    expect(useViewportStore.getState().projectAllOpacity).toBe(0.55);
    expect(useViewportStore.getState().projectOpacityById["cam-a"]).toBe(0.4);
    expect(useViewportStore.getState().projectOpacityById["cam-b"]).toBe(0.9);
    expect(effectiveProjectOpacity(useViewportStore.getState(), "cam-a")).toBe(
      0.55,
    );
    expect(effectiveProjectOpacity(useViewportStore.getState(), "cam-b")).toBe(
      0.55,
    );
    s.setProjectAllCameras(false);
    expect(useViewportStore.getState().projectAllActive).toBe(false);
    expect(useViewportStore.getState().projectCameraIds).toEqual([]);
    expect(useViewportStore.getState().projectOpacityById["cam-a"]).toBe(0.4);
    expect(useViewportStore.getState().projectOpacityById["cam-b"]).toBe(0.9);
    expect(effectiveProjectOpacity(useViewportStore.getState(), "cam-a")).toBe(
      0.4,
    );
    expect(effectiveProjectOpacity(useViewportStore.getState(), "cam-b")).toBe(
      0.9,
    );
  });

  describe("point clouds", () => {
    const cam = (
      id: string,
      posed: boolean,
      pointCloud: boolean,
    ): CameraEntity => ({
      id,
      type: "camera",
      name: id,
      visible: true,
      position: [0, 0, 2],
      rotation: [0, 0, 0],
      restRotation: [0, 0, 0],
      posed,
      fov: 60,
      target: [0, 0, 0],
      color: "#0a84ff",
      pointCloud,
    });

    beforeEach(() => {
      useViewportStore.setState({
        projectAllActive: false,
        projectAllOpacity: 0.8,
        pointCloudOpacityById: {},
        pointCloudSizeById: {},
        showPointClouds: true,
      });
      useViewportStore
        .getState()
        .upsertEntities([
          cam("cam-a", true, false),
          cam("lidar-a", true, true),
          cam("lidar-b", false, true),
        ]);
    });

    it("splits Project all between projectors and point clouds", () => {
      const s = useViewportStore.getState();
      s.setProjectAllCameras(true);
      let st = useViewportStore.getState();
      expect(st.projectAllActive).toBe(true);
      expect(st.projectCameraIds).toEqual(["cam-a"]);
      // Unposed lidar is skipped, same as unposed projectors.
      expect(st.pointCloudIds).toEqual(["lidar-a"]);
      s.setPointCloudPaused("lidar-a", true);
      s.setProjectAllCameras(false);
      st = useViewportStore.getState();
      expect(st.projectAllActive).toBe(false);
      expect(st.projectCameraIds).toEqual([]);
      expect(st.pointCloudIds).toEqual([]);
      expect(st.pointCloudPausedIds).toEqual([]);
    });

    it("enables, pauses, and disables one cloud", () => {
      const s = useViewportStore.getState();
      s.setProjectAllCameras(true);
      s.setPointCloudEnabled("lidar-b", true);
      let st = useViewportStore.getState();
      expect(st.pointCloudIds).toEqual(["lidar-a", "lidar-b"]);
      expect(st.projectAllActive).toBe(false);

      s.setPointCloudPaused("lidar-b", true);
      expect(useViewportStore.getState().pointCloudPausedIds).toEqual([
        "lidar-b",
      ]);
      // No-op writes keep the same array identity.
      const before = useViewportStore.getState().pointCloudPausedIds;
      s.setPointCloudPaused("lidar-b", true);
      expect(useViewportStore.getState().pointCloudPausedIds).toBe(before);

      s.setPointCloudEnabled("lidar-b", false);
      st = useViewportStore.getState();
      expect(st.pointCloudIds).toEqual(["lidar-a"]);
      expect(st.pointCloudPausedIds).toEqual([]);
    });

    it("stores clamped per-camera opacity and size", () => {
      const s = useViewportStore.getState();
      let st = useViewportStore.getState();
      expect(pointCloudOpacityOf(st.pointCloudOpacityById, "lidar-a")).toBe(
        DEFAULT_POINT_CLOUD_OPACITY,
      );
      expect(pointCloudSizeOf(st.pointCloudSizeById, "lidar-a")).toBe(
        DEFAULT_POINT_CLOUD_SIZE,
      );
      s.setPointCloudOpacity("lidar-a", 1.7);
      s.setPointCloudSize("lidar-a", 0.3);
      s.setPointCloudSize("lidar-b", 99);
      st = useViewportStore.getState();
      expect(st.pointCloudOpacityById["lidar-a"]).toBe(1);
      expect(st.pointCloudSizeById["lidar-a"]).toBe(0.3);
      expect(st.pointCloudSizeById["lidar-b"]).toBe(MAX_POINT_CLOUD_SIZE);
      s.setPointCloudSize("lidar-b", -1);
      expect(useViewportStore.getState().pointCloudSizeById["lidar-b"]).toBe(
        MIN_POINT_CLOUD_SIZE,
      );
    });

    it("uses the Project-all override for cloud opacity", () => {
      const s = useViewportStore.getState();
      s.setPointCloudOpacity("lidar-a", 0.3);
      expect(
        effectivePointCloudOpacity(useViewportStore.getState(), "lidar-a"),
      ).toBe(0.3);
      s.setProjectAllCameras(true);
      s.setProjectAllOpacity(0.6);
      expect(
        effectivePointCloudOpacity(useViewportStore.getState(), "lidar-a"),
      ).toBe(0.6);
      expect(useViewportStore.getState().pointCloudOpacityById["lidar-a"]).toBe(
        0.3,
      );
    });

    it("prunes cloud ids when cameras are removed", () => {
      const s = useViewportStore.getState();
      s.setPointCloudEnabled("lidar-a", true);
      s.setPointCloudEnabled("lidar-b", true);
      s.setPointCloudPaused("lidar-a", true);
      s.removeEntity("lidar-a");
      let st = useViewportStore.getState();
      expect(st.pointCloudIds).toEqual(["lidar-b"]);
      expect(st.pointCloudPausedIds).toEqual([]);

      s.upsertEntities([], { removeIds: ["lidar-b"] });
      expect(useViewportStore.getState().pointCloudIds).toEqual([]);

      s.upsertEntities([cam("lidar-c", true, true)]);
      s.setPointCloudEnabled("lidar-c", true);
      s.removeEntitiesByType("camera");
      expect(useViewportStore.getState().pointCloudIds).toEqual([]);

      s.upsertEntities([cam("lidar-d", true, true)]);
      s.setPointCloudEnabled("lidar-d", true);
      s.setPointCloudPaused("lidar-d", true);
      s.clearEntities();
      st = useViewportStore.getState();
      expect(st.pointCloudIds).toEqual([]);
      expect(st.pointCloudPausedIds).toEqual([]);
    });

    it("toggles the global Clouds overlay", () => {
      expect(useViewportStore.getState().showPointClouds).toBe(true);
      useViewportStore.getState().setShowPointClouds(false);
      expect(useViewportStore.getState().showPointClouds).toBe(false);
    });
  });

  it("sets the active tool", () => {
    const s = useViewportStore.getState();
    expect(s.activeTool).toBe("live");
    s.setTool("move");
    expect(useViewportStore.getState().activeTool).toBe("move");
  });

  it("beginEditing selects the new item and returns to Live", () => {
    const s = useViewportStore.getState();
    s.setTool("camera");
    s.beginEditing("draft-1");
    expect(useViewportStore.getState()).toMatchObject({
      selectedId: "draft-1",
      activeTool: "live",
      editFocus: 1,
    });
    s.setTool("region");
    s.beginEditing("draft-2");
    expect(useViewportStore.getState()).toMatchObject({
      selectedId: "draft-2",
      activeTool: "live",
      editFocus: 2,
    });
  });

  it("select returns to Live when the selection changes", () => {
    const s = useViewportStore.getState();
    s.setTool("move");
    s.select("cam-a");
    expect(useViewportStore.getState()).toMatchObject({
      selectedId: "cam-a",
      activeTool: "live",
    });
    s.setTool("rotate");
    s.select("cam-a");
    expect(useViewportStore.getState().activeTool).toBe("rotate");
    s.select("cam-b");
    expect(useViewportStore.getState()).toMatchObject({
      selectedId: "cam-b",
      activeTool: "live",
    });
    s.setTool("move");
    s.select(null);
    expect(useViewportStore.getState()).toMatchObject({
      selectedId: null,
      activeTool: "live",
    });
  });

  it("selectMany sets the primary to the first id and keeps the tool", () => {
    const s = useViewportStore.getState();
    s.setTool("move");
    s.selectMany(["reg-a", "reg-b"]);
    expect(useViewportStore.getState()).toMatchObject({
      selectedId: "reg-a",
      selectedIds: ["reg-a", "reg-b"],
      activeTool: "move",
    });
    s.select("reg-b");
    expect(useViewportStore.getState().selectedIds).toEqual(["reg-b"]);
    s.selectMany([]);
    expect(useViewportStore.getState()).toMatchObject({
      selectedId: null,
      selectedIds: [],
    });
  });

  it("a box selection is discarded by a tool change, select, or clear", () => {
    const area = {
      kind: "geo" as const,
      bounds: { south: 1, west: 2, north: 3, east: 4 },
      min: [0, 0] as [number, number],
      max: [5, 5] as [number, number],
    };
    const s = useViewportStore.getState();
    s.setTool("select");
    s.setAreaSelection(area);
    s.selectMany(["reg-a", "reg-b"]);

    s.setTool("select");
    expect(useViewportStore.getState()).toMatchObject({
      areaSelection: area,
      selectedIds: ["reg-a", "reg-b"],
    });

    s.setTool("move");
    expect(useViewportStore.getState()).toMatchObject({
      activeTool: "move",
      areaSelection: null,
      selectedId: null,
      selectedIds: [],
    });

    s.setTool("select");
    s.setAreaSelection(area);
    s.selectMany(["reg-a"]);
    s.select("cam-a");
    expect(useViewportStore.getState()).toMatchObject({
      areaSelection: null,
      selectedIds: ["cam-a"],
    });

    s.setAreaSelection(area);
    s.selectMany(["reg-a", "reg-b"]);
    s.clearAreaSelection();
    expect(useViewportStore.getState()).toMatchObject({
      areaSelection: null,
      selectedId: null,
      selectedIds: [],
    });
  });

  it("removing a selected entity prunes it from the selection", () => {
    const s = useViewportStore.getState();
    s.upsertEntities([
      {
        id: "reg-a",
        type: "region",
        name: "A",
        visible: true,
        points: [],
        min: [0, 0],
        max: [0, 0],
        height: 1,
        color: "#fff",
        volumetric: false,
        bufferSize: 0,
      } as never,
      {
        id: "reg-b",
        type: "region",
        name: "B",
        visible: true,
        points: [],
        min: [0, 0],
        max: [0, 0],
        height: 1,
        color: "#fff",
        volumetric: false,
        bufferSize: 0,
      } as never,
    ]);
    s.selectMany(["reg-a", "reg-b"]);
    s.removeEntity("reg-a");
    expect(useViewportStore.getState()).toMatchObject({
      selectedId: "reg-b",
      selectedIds: ["reg-b"],
    });
  });

  it("pairs Ortho with the top preset and Persp with persp", () => {
    const s = useViewportStore.getState();
    s.setOrtho(true);
    expect(useViewportStore.getState()).toMatchObject({
      ortho: true,
      viewPreset: "top",
    });
    s.setOrtho(false);
    expect(useViewportStore.getState()).toMatchObject({
      ortho: false,
      viewPreset: "persp",
    });
  });

  it("keeps a local meters area and clears it with its selection", () => {
    const s = useViewportStore.getState();
    s.setAreaSelection({ kind: "local", min: [0, 0], max: [5, 5] });
    s.selectMany(["reg-a"]);
    expect(useViewportStore.getState().areaSelection).toEqual({
      kind: "local",
      min: [0, 0],
      max: [5, 5],
    });
    s.clearAreaSelection();
    expect(useViewportStore.getState()).toMatchObject({
      areaSelection: null,
      selectedIds: [],
    });
  });

  it("a scene map reload bumps the token and drops the stale area box", () => {
    const s = useViewportStore.getState();
    const before = useViewportStore.getState().mapReloadToken;
    s.setAreaSelection({ kind: "local", min: [0, 0], max: [5, 5] });
    s.reloadSceneMap();
    expect(useViewportStore.getState()).toMatchObject({
      mapReloadToken: before + 1,
      areaSelection: null,
    });
  });

  it("tracks map load status, extent and the outside-map count", () => {
    const s = useViewportStore.getState();
    expect(useViewportStore.getState()).toMatchObject({
      mapStatus: "none",
      mapExtent: null,
      marksOutsideMap: 0,
    });
    s.setMapStatus("loading");
    s.setMapExtent({ widthM: 12, heightM: 6 });
    s.setMarksOutsideMap(3);
    expect(useViewportStore.getState()).toMatchObject({
      mapStatus: "loading",
      mapExtent: { widthM: 12, heightM: 6 },
      marksOutsideMap: 3,
    });
    s.setMapStatus("error");
    s.setMapExtent(null);
    s.setMarksOutsideMap(0);
    expect(useViewportStore.getState()).toMatchObject({
      mapStatus: "error",
      mapExtent: null,
      marksOutsideMap: 0,
    });
    s.setMapStatus("none");
  });

  it("stores merge picks and clears them only when there are some", () => {
    const s = useViewportStore.getState();
    s.setMergePicks([{ uuid: "a", index: 0 }]);
    expect(useViewportStore.getState().mergePicks).toHaveLength(1);
    s.clearMergePicks();
    const cleared = useViewportStore.getState().mergePicks;
    expect(cleared).toEqual([]);
    s.clearMergePicks();
    expect(useViewportStore.getState().mergePicks).toBe(cleared);
  });

  it("tracks live region counts without notifying on a repeat count", () => {
    const s = useViewportStore.getState();
    s.setRegionCount("reg-a", 3);
    const before = useViewportStore.getState().regionCounts;
    expect(before["reg-a"]).toBe(3);
    s.setRegionCount("reg-a", 3);
    expect(useViewportStore.getState().regionCounts).toBe(before);
    s.setRegionCount("reg-a", 4);
    expect(useViewportStore.getState().regionCounts["reg-a"]).toBe(4);
  });
});

describe("history (undo/redo)", () => {
  beforeEach(() => {
    resetGeometryModel();
    useViewportStore.getState().clearEntities();
  });

  it("undoes and redoes a region creation", () => {
    const s = useViewportStore.getState();
    s.commitHistory();
    s.upsertEntities([region("a")]);
    expect(useViewportStore.getState().entities["a"]).toBeDefined();

    s.undo();
    expect(useViewportStore.getState().entities["a"]).toBeUndefined();

    s.redo();
    expect(useViewportStore.getState().entities["a"]).toBeDefined();
  });

  it("keeps live marks out of undo", () => {
    const s = useViewportStore.getState();
    s.upsertEntities([mark("m1")], { fromMarks: true });
    s.commitHistory();
    s.upsertEntities([region("a")]);

    s.undo();
    const after = useViewportStore.getState();
    expect(after.entities["a"]).toBeUndefined();
    expect(after.entities["m1"]).toBeDefined();

    s.redo();
    const redone = useViewportStore.getState();
    expect(redone.entities["a"]).toBeDefined();
    expect(redone.entities["m1"]).toBeDefined();
  });

  it("is a no-op with empty stacks", () => {
    const s = useViewportStore.getState();
    expect(() => s.undo()).not.toThrow();
    expect(() => s.redo()).not.toThrow();
    expect(Object.keys(useViewportStore.getState().entities)).toHaveLength(0);
  });
});
