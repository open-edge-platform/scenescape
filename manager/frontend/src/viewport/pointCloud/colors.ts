// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/** Flat tint for xyz-only (stride-3) clouds; matches legacy pointcloud.js. */
export const FLAT_POINT_CLOUD_COLOR = 0x00e5ff;

/** EMA weight applied to each new frame's intensity min/max. */
export const INTENSITY_RANGE_SMOOTHING = 0.15;

/** Smoothed intensity range carried across frames of one cloud. */
export interface IntensityRange {
  min: number | null;
  max: number | null;
}

export function createIntensityRange(): IntensityRange {
  return { min: null, max: null };
}

/** Blue → cyan → green → yellow → red heatmap for t in [0, 1]. */
export function heatColor(t: number): [number, number, number] {
  const x = Math.min(1, Math.max(0, Number.isFinite(t) ? t : 0));
  if (x < 0.25) {
    return [0, x / 0.25, 1];
  }
  if (x < 0.5) {
    return [0, 1, 1 - (x - 0.25) / 0.25];
  }
  if (x < 0.75) {
    return [(x - 0.5) / 0.25, 1, 0];
  }
  return [1, 1 - (x - 0.75) / 0.25, 0];
}

/**
 * Map intensities to RGB (0–1 floats) using a range smoothed across frames
 * so colors do not flicker as per-frame extremes jitter. Mutates `range`.
 * Writes into `out` when it has room for `count * 3` floats.
 */
export function intensityToColors(
  intensities: Float32Array,
  range: IntensityRange,
  count: number = intensities.length,
  out?: Float32Array,
): Float32Array {
  const n = Math.max(0, Math.min(count, intensities.length));
  const colors = out && out.length >= n * 3 ? out : new Float32Array(n * 3);
  let min = Infinity;
  let max = -Infinity;
  for (let i = 0; i < n; i++) {
    const v = intensities[i];
    if (!Number.isFinite(v)) {
      continue;
    }
    if (v < min) {
      min = v;
    }
    if (v > max) {
      max = v;
    }
  }
  if (!Number.isFinite(min) || !Number.isFinite(max) || max <= min) {
    min = 0;
    max = 1;
  }
  if (range.min == null || range.max == null) {
    range.min = min;
    range.max = max;
  } else {
    range.min =
      range.min * (1 - INTENSITY_RANGE_SMOOTHING) +
      min * INTENSITY_RANGE_SMOOTHING;
    range.max =
      range.max * (1 - INTENSITY_RANGE_SMOOTHING) +
      max * INTENSITY_RANGE_SMOOTHING;
  }
  const lo = range.min;
  const span = Math.max(range.max - lo, 1e-6);
  for (let i = 0; i < n; i++) {
    const raw = Number.isFinite(intensities[i]) ? intensities[i] : lo;
    const c = heatColor((raw - lo) / span);
    colors[i * 3] = c[0];
    colors[i * 3 + 1] = c[1];
    colors[i * 3 + 2] = c[2];
  }
  return colors;
}
