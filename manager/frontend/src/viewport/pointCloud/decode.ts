// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/**
 * Point-cloud MQTT payload decode. Port of
 * manager/backend/manager/static/js/pointcloud_decode.mjs (keep in sync).
 */

/** Hard cap on points accepted from an untrusted MQTT payload. */
export const MAX_POINT_CLOUD_POINTS = 100000;

export type PointCloudStride = 3 | 4;

export interface DecodedPointCloud {
  positions: Float32Array;
  intensities: Float32Array | null;
}

/**
 * Sensor points in the camera rig's local frame (three.js / OpenGL: lens
 * looks down -Z, +Y up), ready to place under the rig pose.
 */
export interface PointCloudFrame {
  /** xyz triples; only the first `count` points are valid. */
  positions: Float32Array;
  /** Per-point intensity (stride-4 payloads), else null. */
  intensities: Float32Array | null;
  count: number;
}

/**
 * Maximum decoded byte length for a given stride (float32 = 4 bytes).
 * Reject oversized base64 payloads before allocating typed arrays.
 */
export function maxDecodedBytes(stride: number): number {
  return MAX_POINT_CLOUD_POINTS * stride * 4;
}

/**
 * Decode a base64 xyz[+intensity] float32 payload into Float32Arrays.
 * Validates stride, rejects oversized decoded buffers, and clamps count to
 * the decoded buffer and MAX_POINT_CLOUD_POINTS.
 */
export function decodePointCloudPayload(
  b64: unknown,
  count: unknown,
  stride: number = 4,
): DecodedPointCloud | null {
  if (stride !== 3 && stride !== 4) {
    return null;
  }
  if (typeof b64 !== "string" || !b64) {
    return null;
  }
  const requested = Number(count);
  if (!Number.isFinite(requested) || requested <= 0) {
    return null;
  }

  let binary: string;
  try {
    binary = atob(b64);
  } catch {
    return null;
  }
  // Bound decoded size before allocating aligned buffers (count clamp alone
  // does not stop a huge points string with a small claimed count).
  if (binary.length > maxDecodedBytes(stride) || binary.length % 4 !== 0) {
    return null;
  }

  // Fresh ArrayBuffer so the Float32Array view is always 4-byte aligned.
  const aligned = new ArrayBuffer(binary.length);
  const bytes = new Uint8Array(aligned);
  for (let i = 0; i < binary.length; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  const floats = new Float32Array(aligned);
  const fromBytes = Math.floor(floats.length / stride);
  const safeCount = Math.min(
    Math.floor(requested),
    fromBytes,
    MAX_POINT_CLOUD_POINTS,
  );
  if (safeCount <= 0) {
    return null;
  }

  const positions = new Float32Array(safeCount * 3);
  const intensities = stride >= 4 ? new Float32Array(safeCount) : null;
  for (let i = 0; i < safeCount; i++) {
    const src = i * stride;
    const dst = i * 3;
    positions[dst] = floats[src];
    positions[dst + 1] = floats[src + 1];
    positions[dst + 2] = floats[src + 2];
    if (intensities) {
      intensities[i] = floats[src + 3];
    }
  }
  return { positions, intensities };
}

/**
 * SceneScape / OpenCV sensor frame (y-down, z-forward) → rig-local OpenGL
 * frame via (x, -y, -z). Drops points with non-finite coordinates.
 */
export function openCvToRigLocal(
  decoded: DecodedPointCloud,
): PointCloudFrame | null {
  const src = decoded.positions;
  const srcIntensity = decoded.intensities;
  const n = Math.floor(src.length / 3);
  const positions = new Float32Array(n * 3);
  const intensities = srcIntensity ? new Float32Array(n) : null;
  let count = 0;
  for (let i = 0; i < n; i++) {
    const x = src[i * 3];
    const y = src[i * 3 + 1];
    const z = src[i * 3 + 2];
    if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) {
      continue;
    }
    const dst = count * 3;
    positions[dst] = x;
    positions[dst + 1] = -y;
    positions[dst + 2] = -z;
    if (intensities && srcIntensity) {
      intensities[count] = srcIntensity[i];
    }
    count++;
  }
  if (count === 0) {
    return null;
  }
  return { positions, intensities, count };
}

/**
 * Parse a `scenescape/pointcloud/camera/<id>` JSON message
 * (`{ points: base64, count, stride? }`) into a rig-local frame.
 */
export function decodePointCloudMessage(msg: unknown): PointCloudFrame | null {
  if (!msg || typeof msg !== "object") {
    return null;
  }
  const { points, count, stride } = msg as {
    points?: unknown;
    count?: unknown;
    stride?: unknown;
  };
  if (!points || !count) {
    return null;
  }
  const s = stride == null || stride === 0 ? 4 : Number(stride);
  const decoded = decodePointCloudPayload(points, count, s);
  return decoded ? openCvToRigLocal(decoded) : null;
}
