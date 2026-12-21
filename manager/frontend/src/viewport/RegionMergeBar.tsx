// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useViewportStore } from "./store";

/**
 * Progress bar for merging regions or tripwires: points picked with Ctrl+click
 * on the selected entity. Shown while any are picked.
 */
export function RegionMergeBar() {
  const picks = useViewportStore((s) => s.mergePicks);
  const isTripwire = useViewportStore(
    (s) =>
      (s.selectedId ? s.entities[s.selectedId]?.type : undefined) ===
      "tripwire",
  );
  const clearMergePicks = useViewportStore((s) => s.clearMergePicks);

  if (picks.length === 0) {
    return null;
  }

  const label = isTripwire ? "Join tripwires" : "Merge regions";
  const note = isTripwire
    ? `Join tripwires: ${picks.length} of 2 points picked. Ctrl+click one end point on each of two tripwires.`
    : `Merge regions: ${picks.length} of 4 points picked. Ctrl+click two points on each of two regions.`;

  return (
    <div
      className="ss-area-bar ss-area-bar--top"
      role="status"
      aria-label={label}
    >
      <span className="ss-area-bar-note">{note}</span>
      <button
        type="button"
        className="ss-area-bar-btn"
        onClick={() => clearMergePicks()}
      >
        Cancel
      </button>
    </div>
  );
}
