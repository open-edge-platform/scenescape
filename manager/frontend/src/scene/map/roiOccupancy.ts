// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/**
 * ROI / singleton occupancy coloring for the React map (ported from sscape.js).
 */

export type OccupancySectors = {
  thresholds: { color: string; color_min: number }[];
  range_max: number;
};

const roiSectors: Record<string, OccupancySectors> = {};
const singletonSectors: Record<string, OccupancySectors> = {};
const roiOccupancy: Record<string, number> = {};
let coloringEnabled =
  typeof localStorage !== "undefined" &&
  localStorage.getItem("visualize_rois") === "true";

export function normalizeOccupancySectors(
  entry: unknown,
): OccupancySectors | null {
  if (!entry || typeof entry !== "object") {
    return null;
  }
  const row = entry as Record<string, unknown>;
  const raw = row.sectors;
  if (!raw) {
    return null;
  }
  if (typeof raw === "object" && !Array.isArray(raw)) {
    const obj = raw as { thresholds?: unknown; range_max?: unknown };
    if (Array.isArray(obj.thresholds)) {
      return {
        thresholds: obj.thresholds as OccupancySectors["thresholds"],
        range_max:
          obj.range_max != null
            ? Number(obj.range_max)
            : row.range_max != null
              ? Number(row.range_max)
              : 10,
      };
    }
  }
  if (Array.isArray(raw)) {
    return {
      thresholds: raw as OccupancySectors["thresholds"],
      range_max: row.range_max != null ? Number(row.range_max) : 10,
    };
  }
  return null;
}

function colorForValue(
  id: string,
  value: number,
  sectors: Record<string, OccupancySectors>,
): string {
  let color = "white";
  const entry = sectors[id];
  if (!entry) {
    return color;
  }
  const { thresholds, range_max } = entry;
  if (value <= range_max) {
    for (const sector of thresholds) {
      if (value >= sector.color_min) {
        color = sector.color;
      }
    }
  }
  return color;
}

export function isRoiColoringEnabled(): boolean {
  return coloringEnabled;
}

export function setRoiColoringEnabled(enabled: boolean): void {
  coloringEnabled = enabled;
  localStorage.setItem("visualize_rois", enabled ? "true" : "false");
  const svg = document.getElementById("svgout");
  svg?.classList.toggle("show-roi-names", enabled);
  reapplyRoiColors();
}

export function syncRoiColorSectors(
  uuid: string,
  sectorsPayload: OccupancySectors,
): void {
  const normalized = normalizeOccupancySectors({
    sectors: sectorsPayload,
    range_max: sectorsPayload.range_max,
  });
  if (normalized && normalized.thresholds.length > 0) {
    roiSectors[uuid] = normalized;
  }
}

export function setRoiOccupancy(roiId: string, occupancy: number): void {
  roiOccupancy[roiId] = occupancy;
  applyRoiColor(roiId);
  // The 3D viewport tints regions from this event.
  window.dispatchEvent(
    new CustomEvent("ss-roi-occupancy", {
      detail: { uuid: roiId, count: occupancy },
    }),
  );
}

function applyRoiColor(roiId: string): void {
  const value = roiOccupancy[roiId] ?? 0;
  const polygons = document.querySelectorAll(
    `#roi_${CSS.escape(String(roiId))} polygon`,
  );
  polygons.forEach((poly) => {
    const el = poly as HTMLElement;
    if (coloringEnabled) {
      el.style.fill = colorForValue(roiId, value, roiSectors);
      el.style.fillOpacity = "0.4";
    } else {
      el.style.fill = "";
      el.style.fillOpacity = "";
    }
  });
}

export function reapplyRoiColors(): void {
  Object.keys(roiSectors).forEach((uuid) => applyRoiColor(uuid));
}

export function setSensorAreaColor(
  sensorId: string,
  value: number,
  area?: string,
): void {
  const selector =
    area === "circle"
      ? `#sensor_${CSS.escape(sensorId)} circle.area, #child_sensor_${CSS.escape(sensorId)} circle.area`
      : area === "poly"
        ? `#sensor_${CSS.escape(sensorId)} polygon.area, #child_sensor_${CSS.escape(sensorId)} polygon.area`
        : null;
  if (!selector) {
    return;
  }
  const sensorArea = document.querySelector(selector) as HTMLElement | null;
  if (!sensorArea) {
    return;
  }
  if (coloringEnabled) {
    sensorArea.style.fill = colorForValue(sensorId, value, singletonSectors);
    sensorArea.style.fillOpacity = "0.4";
  } else {
    sensorArea.style.fill = "";
    sensorArea.style.fillOpacity = "";
  }
}

/** Seed ROI sectors from `#id_rois` JSON (bootstrap / hidden input). */
export function seedRoiSectorsFromDom(): void {
  const el = document.getElementById("id_rois") as HTMLInputElement | null;
  if (!el?.value) {
    return;
  }
  try {
    const rois = JSON.parse(el.value) as unknown[];
    if (!Array.isArray(rois)) {
      return;
    }
    rois.forEach((raw) => {
      if (!raw || typeof raw !== "object") {
        return;
      }
      const row = raw as { uuid?: string };
      const uuid = String(row.uuid || "").trim();
      if (!uuid) {
        return;
      }
      const sectors = normalizeOccupancySectors(raw);
      if (sectors && sectors.thresholds.length > 0) {
        roiSectors[uuid] = sectors;
      }
    });
  } catch {
    /* ignore malformed seed */
  }
  const toggle = document.getElementById(
    "coloring-switch",
  ) as HTMLInputElement | null;
  if (toggle) {
    toggle.checked = coloringEnabled;
  }
  document
    .getElementById("svgout")
    ?.classList.toggle("show-roi-names", coloringEnabled);
  reapplyRoiColors();
}

/** Install window bridges used by legacyBridge + editors. */
export function installRoiOccupancyBridges(): void {
  window.ssSyncRoiColorSectors = syncRoiColorSectors;
  window.ssReapplyRoiColors = reapplyRoiColors;
}
