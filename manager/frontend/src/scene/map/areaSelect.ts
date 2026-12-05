// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/**
 * "Select Area" tool state: a rectangle dragged on the map (scene-local meters)
 * that scopes OSM ROI suggestions to ROIs overlapping it.
 */

export type SelectionBounds = {
  minX: number;
  minY: number;
  maxX: number;
  maxY: number;
};

type Snapshot = { armed: boolean; bounds: SelectionBounds | null };

let armed = false;
let bounds: SelectionBounds | null = null;
let snapshot: Snapshot = { armed, bounds };
const listeners = new Set<() => void>();

function emit(): void {
  snapshot = { armed, bounds };
  listeners.forEach((l) => l());
}

export function subscribeAreaSelect(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function getAreaSelectSnapshot(): Snapshot {
  return snapshot;
}

/** Arm the tool so the next drag on the map draws a new rectangle. */
export function beginSelectArea(): void {
  armed = true;
  bounds = null;
  emit();
}

export function clearSelectionArea(): void {
  armed = false;
  bounds = null;
  emit();
}

export function getSelectionBoundsMeters(): SelectionBounds | null {
  return bounds;
}

/**
 * Finish a drag between two scene-local points. Returns false (and keeps the tool
 * disarmed with no selection) when the drag is only a click.
 */
export function commitSelection(
  a: [number, number],
  b: [number, number],
  minSpanMeters: number,
): boolean {
  armed = false;
  const next: SelectionBounds = {
    minX: Math.min(a[0], b[0]),
    minY: Math.min(a[1], b[1]),
    maxX: Math.max(a[0], b[0]),
    maxY: Math.max(a[1], b[1]),
  };
  const small =
    next.maxX - next.minX < minSpanMeters &&
    next.maxY - next.minY < minSpanMeters;
  bounds = small ? null : next;
  emit();
  return !small;
}
