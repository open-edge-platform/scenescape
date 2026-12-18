// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { CameraEntity } from "../types";
import { getViewportState } from "../store";
import { getCalibrateState, type PriorPose } from "./calibrateStore";

export type CalibrateCameraOption = {
  id: string;
  sensorId: string;
  name: string;
};

export function poseSnapshot(entity: CameraEntity): PriorPose {
  return {
    position: [...entity.position],
    rotation: [...entity.rotation],
    restRotation: [...entity.restRotation],
    posed: entity.posed,
    fov: entity.fov,
  };
}

/** Treat the camera's current pose as the one to restore (e.g. after Save). */
export function commitPriorPose(cameraId: string): void {
  if (getCalibrateState().cameraId !== cameraId) {
    return;
  }
  const entity = getViewportState().entities[cameraId];
  if (entity?.type === "camera") {
    getCalibrateState().setPriorPose(poseSnapshot(entity));
  }
}

/** Put the calibrated camera back to the pose it had before the session. */
export function restorePriorPose(): void {
  const { cameraId, priorPose } = getCalibrateState();
  if (!cameraId || !priorPose) {
    return;
  }
  getViewportState().updateEntity(cameraId, { ...priorPose });
}

/**
 * Switch the calibrate session to another camera, confirming if dirty.
 * Returns false when the camera is unknown or the user declines.
 */
export function switchCalibrateCamera(
  id: string,
  cameras: CalibrateCameraOption[],
): boolean {
  const cam = cameras.find((c) => c.id === id);
  if (!cam) {
    return false;
  }
  if (
    getCalibrateState().dirty &&
    !window.confirm("Switch camera and discard points?")
  ) {
    return false;
  }
  restorePriorPose();
  getCalibrateState().enter({
    cameraId: cam.id,
    sensorId: cam.sensorId,
    cameraName: cam.name,
  });
  // Keep the outliner selection on the camera being calibrated.
  getViewportState().select(cam.id);
  return true;
}
