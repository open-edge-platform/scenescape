// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/**
 * Regions-tab grouping state: ROIs are grouped by `roi_type`, and each group has a
 * map visibility toggle and a color (shared by the group box and the ROI outlines).
 */

export const UNCATEGORIZED_ROI_TYPE_LABEL = "Uncategorized";

/** Saturated colors so a group box is relatable to its outlines on the map. */
export const ROI_GROUP_COLOR_PALETTE = [
  "#e6194b",
  "#3cb44b",
  "#ffe119",
  "#4363d8",
  "#f58231",
  "#911eb4",
  "#42d4f4",
  "#f032e6",
  "#469990",
  "#000075",
  "#800000",
] as const;

const deselected = new Set<string>();
const colorOverrides = new Map<string, string>();
const stickyColors = new Map<string, string>();
const listeners = new Set<() => void>();
let version = 0;

function emit(): void {
  version += 1;
  listeners.forEach((l) => l());
}

export function subscribeRoiGroups(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function getRoiGroupsVersion(): number {
  return version;
}

/** Group key for a ROI type; ROIs without a type share the "" group. */
export function roiGroupKey(roiType: string | null | undefined): string {
  return (roiType ?? "").trim();
}

export function isRoiGroupDeselected(key: string): boolean {
  return deselected.has(key);
}

/** Group keys in display order: alphabetical, with the untyped group last. */
export function sortedGroupKeys(keys: Iterable<string>): string[] {
  return Array.from(new Set(keys)).sort((a, b) => {
    if (a === b) {
      return 0;
    }
    if (a === "") {
      return 1;
    }
    if (b === "") {
      return -1;
    }
    return a.localeCompare(b);
  });
}

/** Deterministic fallback used once every palette color is taken. */
function hashColor(key: string): string {
  let hash = 0;
  for (let i = 0; i < key.length; i += 1) {
    hash = (hash * 31 + key.charCodeAt(i)) >>> 0;
  }
  return ROI_GROUP_COLOR_PALETTE[hash % ROI_GROUP_COLOR_PALETTE.length];
}

/**
 * Colors for the active groups: a user override wins, otherwise a sticky
 * auto-assigned palette color that stays distinct across the given keys.
 */
export function resolveRoiGroupColors(keys: string[]): Map<string, string> {
  const result = new Map<string, string>();
  const used = new Set<string>();
  for (const key of keys) {
    let color = colorOverrides.get(key);
    if (!color) {
      const sticky = stickyColors.get(key);
      if (sticky && !used.has(sticky)) {
        color = sticky;
      } else {
        color =
          ROI_GROUP_COLOR_PALETTE.find((c) => !used.has(c)) ?? hashColor(key);
        stickyColors.set(key, color);
      }
    }
    used.add(color);
    result.set(key, color);
  }
  return result;
}

/** Color of one group (for the map); falls back to a stable hash color. */
export function roiGroupColor(key: string): string {
  return colorOverrides.get(key) ?? stickyColors.get(key) ?? hashColor(key);
}

export function setRoiGroupSelected(key: string, selected: boolean): void {
  if (selected) {
    deselected.delete(key);
  } else {
    deselected.add(key);
  }
  emit();
}

export function setRoiGroupColor(key: string, color: string): void {
  colorOverrides.set(key, color);
  emit();
}

/** Carry visibility and color from a renamed group to its new key. */
export function renameRoiGroup(oldKey: string, newKey: string): void {
  if (oldKey === newKey) {
    return;
  }
  if (deselected.delete(oldKey)) {
    deselected.add(newKey);
  }
  const override = colorOverrides.get(oldKey);
  if (override !== undefined) {
    colorOverrides.set(newKey, override);
    colorOverrides.delete(oldKey);
  }
  const sticky = stickyColors.get(oldKey);
  if (sticky !== undefined) {
    stickyColors.set(newKey, sticky);
    stickyColors.delete(oldKey);
  }
  emit();
}

/**
 * Hidden groups are skipped on save only for unsaved OSM suggestions; ROIs that
 * already exist are still saved (never deleted by hiding them).
 */
export function isDroppedOnSave(roi: {
  roi_type?: string | null;
  osm_derived?: boolean;
}): boolean {
  return Boolean(roi.osm_derived) && deselected.has(roiGroupKey(roi.roi_type));
}

/** Test helper. */
export function resetRoiGroups(): void {
  deselected.clear();
  colorOverrides.clear();
  stickyColors.clear();
  emit();
}
