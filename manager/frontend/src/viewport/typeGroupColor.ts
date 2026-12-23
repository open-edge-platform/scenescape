// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/** Outline color of entities that have no type (not a group). */
export const UNGROUPED_COLOR = "#8e8e93";

const GROUP_HUE_STEPS = 24;

/** Stable 32-bit hash (FNV-1a) so a type keeps its color across sessions. */
function hashString(text: string): number {
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return h >>> 0;
}

function hslToHex(h: number, s: number, l: number): string {
  const a = s * Math.min(l, 1 - l);
  const channel = (n: number) => {
    const k = (n + h / 30) % 12;
    const v = l - a * Math.max(-1, Math.min(k - 3, 9 - k, 1));
    return Math.round(v * 255)
      .toString(16)
      .padStart(2, "0");
  };
  return `#${channel(0)}${channel(8)}${channel(4)}`;
}

/**
 * Outline color for a named type, shared by the 3D view and the Outliner so a
 * line on the map can be matched to its group. Derived from the type name, so
 * the case does not matter. Pass a trimmed, non-empty type name.
 */
export function typeGroupColor(key: string): string {
  const hue =
    (hashString(key.toLowerCase()) % GROUP_HUE_STEPS) * (360 / GROUP_HUE_STEPS);
  return hslToHex(hue, 0.75, 0.6);
}
