// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/**
 * Child-scene overlay snapshot for the React map.
 * Seeded from hidden `#id_child_*` inputs; refreshed via `ss-child-overlays`.
 */

export type ChildRoiOverlay = {
  uuid: string;
  title?: string;
  from_child_scene?: string;
  points: number[][];
};

export type ChildTripwireOverlay = {
  uuid: string;
  title?: string;
  from_child_scene?: string;
  points: number[][];
};

export type ChildSensorOverlay = {
  title: string;
  from_child_scene?: string;
  area?: string;
  x?: number;
  y?: number;
  radius?: number;
  points?: number[][];
};

export type ChildOverlaysSnapshot = {
  rois: ChildRoiOverlay[];
  tripwires: ChildTripwireOverlay[];
  sensors: ChildSensorOverlay[];
};

const EMPTY: ChildOverlaysSnapshot = {
  rois: [],
  tripwires: [],
  sensors: [],
};

let snapshot: ChildOverlaysSnapshot = EMPTY;
const listeners = new Set<() => void>();

function notify(): void {
  listeners.forEach((fn) => fn());
}

function parseJsonArray(raw: string | null | undefined): unknown[] {
  if (!raw || !raw.trim()) {
    return [];
  }
  try {
    const parsed = JSON.parse(raw) as unknown;
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

function asPoint(value: unknown): number[] | null {
  if (!Array.isArray(value) || value.length < 2) {
    return null;
  }
  const x = Number(value[0]);
  const y = Number(value[1]);
  if (!Number.isFinite(x) || !Number.isFinite(y)) {
    return null;
  }
  return [x, y];
}

function normalizeRoi(raw: unknown): ChildRoiOverlay | null {
  if (!raw || typeof raw !== "object") {
    return null;
  }
  const row = raw as Record<string, unknown>;
  const uuid = String(row.uuid || "").trim();
  if (!uuid) {
    return null;
  }
  const points = Array.isArray(row.points)
    ? row.points.map(asPoint).filter(Boolean)
    : [];
  if (points.length < 3) {
    return null;
  }
  return {
    uuid,
    title: row.title != null ? String(row.title).trim() : "",
    from_child_scene:
      row.from_child_scene != null ? String(row.from_child_scene) : "",
    points: points as number[][],
  };
}

function normalizeTrip(raw: unknown): ChildTripwireOverlay | null {
  if (!raw || typeof raw !== "object") {
    return null;
  }
  const row = raw as Record<string, unknown>;
  const uuid = String(row.uuid || "").trim();
  if (!uuid) {
    return null;
  }
  const points = Array.isArray(row.points)
    ? row.points.map(asPoint).filter(Boolean)
    : [];
  if (points.length < 2) {
    return null;
  }
  return {
    uuid,
    title: row.title != null ? String(row.title).trim() : "",
    from_child_scene:
      row.from_child_scene != null ? String(row.from_child_scene) : "",
    points: points as number[][],
  };
}

function normalizeSensor(raw: unknown): ChildSensorOverlay | null {
  if (!raw || typeof raw !== "object") {
    return null;
  }
  const row = raw as Record<string, unknown>;
  const title = String(row.title || "").trim();
  if (!title) {
    return null;
  }
  const points = Array.isArray(row.points)
    ? (row.points.map(asPoint).filter(Boolean) as number[][])
    : undefined;
  return {
    title,
    from_child_scene:
      row.from_child_scene != null ? String(row.from_child_scene) : "",
    area: row.area != null ? String(row.area) : undefined,
    x: row.x != null ? Number(row.x) : undefined,
    y: row.y != null ? Number(row.y) : undefined,
    radius: row.radius != null ? Number(row.radius) : undefined,
    points,
  };
}

/** Normalize a full overlays payload (API / MQTT / hidden inputs). */
export function normalizeChildOverlays(raw: {
  rois?: unknown;
  tripwires?: unknown;
  sensors?: unknown;
}): ChildOverlaysSnapshot {
  const rois = (Array.isArray(raw.rois) ? raw.rois : [])
    .map(normalizeRoi)
    .filter(Boolean) as ChildRoiOverlay[];
  const tripwires = (Array.isArray(raw.tripwires) ? raw.tripwires : [])
    .map(normalizeTrip)
    .filter(Boolean) as ChildTripwireOverlay[];
  const sensors = (Array.isArray(raw.sensors) ? raw.sensors : [])
    .map(normalizeSensor)
    .filter(Boolean) as ChildSensorOverlay[];
  return { rois, tripwires, sensors };
}

export function readChildOverlaysFromDom(): ChildOverlaysSnapshot {
  const roisEl = document.getElementById(
    "id_child_rois",
  ) as HTMLInputElement | null;
  const tripsEl = document.getElementById(
    "child_tripwires",
  ) as HTMLInputElement | null;
  const sensorsEl = document.getElementById(
    "child_sensors",
  ) as HTMLInputElement | null;
  return normalizeChildOverlays({
    rois: parseJsonArray(roisEl?.value),
    tripwires: parseJsonArray(tripsEl?.value),
    sensors: parseJsonArray(sensorsEl?.value),
  });
}

export function getChildOverlaysSnapshot(): ChildOverlaysSnapshot {
  return snapshot;
}

export function setChildOverlaysSnapshot(next: ChildOverlaysSnapshot): void {
  snapshot = next;
  notify();
}

export function subscribeChildOverlays(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Apply DOM seed + listen for `ss-child-overlays` full snapshots. */
export function bindChildOverlaysEvents(): () => void {
  setChildOverlaysSnapshot(readChildOverlaysFromDom());
  const onSnapshot = (ev: Event) => {
    const detail = (ev as CustomEvent<Partial<ChildOverlaysSnapshot>>).detail;
    setChildOverlaysSnapshot(
      normalizeChildOverlays({
        rois: detail?.rois,
        tripwires: detail?.tripwires,
        sensors: detail?.sensors,
      }),
    );
  };
  window.addEventListener("ss-child-overlays", onSnapshot);
  return () => {
    window.removeEventListener("ss-child-overlays", onSnapshot);
  };
}
