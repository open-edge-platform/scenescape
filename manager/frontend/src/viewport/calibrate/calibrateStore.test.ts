// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { beforeEach, describe, expect, it } from "vitest";
import type { FitDiagnosticsView } from "./fitDiagnostics";
import { useCalibrateStore } from "./calibrateStore";

const VIEW: FitDiagnosticsView = {
  status: "good",
  summary: "test",
  thresholdPx: 10,
  rmsPx: 0.5,
  rows: [],
  geometryWarnings: [],
};

function store() {
  return useCalibrateStore.getState();
}

function readyWithPoints() {
  store().exit();
  store().enter({ cameraId: "1", sensorId: "s", cameraName: "cam" });
  store().replacePoints(
    [
      [1, 2],
      [3, 4],
      [5, 6],
      [7, 8],
    ],
    [
      [0, 0, 0],
      [1, 0, 0],
      [1, 1, 0],
      [0, 1, 0],
    ],
    false,
  );
  store().setFitStatus("ready", VIEW);
}

describe("calibrate store fit state", () => {
  beforeEach(() => {
    store().exit();
  });

  it.each([
    ["addCamPoint", () => store().addCamPoint([9, 9])],
    ["addMapPoint", () => store().addMapPoint([9, 9, 0])],
    ["moveCamPoint", () => store().moveCamPoint(0, [9, 9])],
    ["moveMapPoint", () => store().moveMapPoint(0, [9, 9, 0])],
    ["removeCamPointAt", () => store().removeCamPointAt(0)],
    ["removeMapPointAt", () => store().removeMapPointAt(0)],
    ["undoPoint", () => store().undoPoint()],
    ["replacePoints", () => store().replacePoints([[1, 1]], [[1, 1, 0]])],
  ])("%s marks fit stale and keeps the last view", (_name, change) => {
    readyWithPoints();
    change();
    expect(store().fit.status).toBe("stale");
    expect(store().fit.view).toBe(VIEW);
  });

  it("keeps the view when status changes without a view argument", () => {
    readyWithPoints();
    store().setFitStatus("pending");
    expect(store().fit.status).toBe("pending");
    expect(store().fit.view).toBe(VIEW);
  });

  it("clears the view when null is passed", () => {
    readyWithPoints();
    store().setFitStatus("failed", null);
    expect(store().fit).toEqual({ status: "failed", view: null });
  });

  it.each([
    ["exit", () => store().exit()],
    ["resetPoints", () => store().resetPoints()],
    [
      "enter",
      () => store().enter({ cameraId: "2", sensorId: "s", cameraName: "b" }),
    ],
  ])("%s resets fit to idle", (_name, reset) => {
    readyWithPoints();
    reset();
    expect(store().fit).toEqual({ status: "idle", view: null });
  });

  it("does not change dirty or step when fit is set", () => {
    readyWithPoints();
    const before = { dirty: store().dirty, step: store().step };
    store().setFitStatus("ready", VIEW);
    expect({ dirty: store().dirty, step: store().step }).toEqual(before);
  });
});
