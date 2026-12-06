// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/** Client-side mirrors of manager/validators.py; the server stays authoritative. */

const SCENE_NAME_RE = /^(?!.*\.\.)(?!\.)[\p{L}\p{N}_ \-.]+$/u;
const CAMERA_ID_MAX_LENGTH = 20;
const CAMERA_ID_FORBIDDEN = ["/", "+", "#", "\u0000"];

export const SCENE_NAME_HINT =
  "Letters, digits, spaces, dashes, underscores and dots; must not start with a dot or contain '..'.";

/** MQTT topic-segment rules apply only when MLOps Flow is enabled (matches CamSerializer). */
export function cameraIdHint(mlopsFlow = true): string {
  if (mlopsFlow) {
    return `Up to ${CAMERA_ID_MAX_LENGTH} characters, without '/', '+' or '#' (used as an MQTT topic level).`;
  }
  return `Up to ${CAMERA_ID_MAX_LENGTH} characters.`;
}

/** @deprecated Prefer cameraIdHint(mlopsFlow); kept for call sites that assume MLOps on. */
export const CAMERA_ID_HINT = cameraIdHint(true);

export function sceneNameError(name: string): string | null {
  const value = name.trim();
  if (!value) {
    return "Scene name is required";
  }
  return SCENE_NAME_RE.test(value)
    ? null
    : `Invalid scene name. ${SCENE_NAME_HINT}`;
}

export function cameraIdError(
  id: string,
  options?: { mlopsFlow?: boolean },
): string | null {
  const value = id.trim();
  if (!value) {
    return "Camera ID is required";
  }
  if (value.length > CAMERA_ID_MAX_LENGTH) {
    return `Camera ID must contain no more than ${CAMERA_ID_MAX_LENGTH} characters.`;
  }
  // Match CamUpdateForm / CamSerializer: forbid MQTT wildcards only under MLOps.
  const mlopsFlow = options?.mlopsFlow ?? true;
  if (mlopsFlow && CAMERA_ID_FORBIDDEN.some((c) => value.includes(c))) {
    return "Camera ID must be a single MQTT topic segment without '/', '+', or '#'.";
  }
  return null;
}
