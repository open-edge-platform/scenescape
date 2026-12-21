// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { api, type CalculateIntrinsicsResponse } from "../../lib/rest";
import type { CalibratePair, CameraOptics } from "./types";

/**
 * Display-only fit check for the calibrate fit diagnostics.
 *
 * All intrinsics stay fixed at `optics`, so the result shows how well the
 * current optics fit the points. `pixelsPerMeter` comes from the scene scale
 * and sets the RANSAC threshold. `rejectOutliers` is omitted so the server
 * default applies. The caller must not use the response to change the pose.
 */
export async function requestFitDiagnostics(
  authToken: string,
  pairs: CalibratePair[],
  optics: CameraOptics,
  mapScale: number | null,
): Promise<CalculateIntrinsicsResponse> {
  const pixelsPerMeter =
    mapScale !== null && Number.isFinite(mapScale) && mapScale > 0
      ? mapScale
      : undefined;
  return api.calculateIntrinsics(authToken, {
    camPoints: pairs.map((p) => [p.cam[0], p.cam[1]]),
    mapPoints: pairs.map((p) => [p.map[0], p.map[1], p.map[2]]),
    fixIntrinsics: {
      fx: true,
      fy: true,
      cx: true,
      cy: true,
      k1: true,
      k2: true,
      k3: true,
      p1: true,
      p2: true,
    },
    intrinsics: [
      [optics.fx, 0, optics.cx],
      [0, optics.fy, optics.cy],
      [0, 0, 1],
    ],
    distortion: [optics.k1, optics.k2, optics.p1, optics.p2, optics.k3],
    imageSize: [optics.width, optics.height],
    pixelsPerMeter,
  });
}
