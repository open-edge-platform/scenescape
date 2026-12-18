// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useViewportStore } from "./store";

/**
 * Progress bar for merging regions: points picked with Ctrl+click on the
 * selected region (two per region, on two regions). Shown while any are picked.
 */
export function RegionMergeBar() {
  const picks = useViewportStore((s) => s.mergePicks);
  const clearMergePicks = useViewportStore((s) => s.clearMergePicks);

  if (picks.length === 0) {
    return null;
  }

  return (
    <div
      className="ss-area-bar ss-area-bar--top"
      role="status"
      aria-label="Merge regions"
    >
      <span className="ss-area-bar-note">
        {`Merge regions: ${picks.length} of 4 points picked. Ctrl+click two points on each of two regions.`}
      </span>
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
