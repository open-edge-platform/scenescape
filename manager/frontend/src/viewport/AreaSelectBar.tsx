// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { MAX_OSM_BBOX_SPAN_DEG, isOsmBboxTooLarge } from "../lib/geoCoords";
import { useViewportStore } from "./store";

/**
 * Bar shown after a Select-area drag: the box size and how many regions and
 * tripwires it selected (Delete removes them). On a geospatial scene the
 * Analytics > Region and Tripwire Auto buttons then suggest OSM ROIs and
 * tripwires for just this box. Cancel or Esc clears the box.
 */
export function AreaSelectBar() {
  const area = useViewportStore((s) => s.areaSelection);
  const selectedCount = useViewportStore((s) => s.selectedIds.length);
  const clearAreaSelection = useViewportStore((s) => s.clearAreaSelection);

  if (!area) {
    return null;
  }

  const picked = `${selectedCount} selected`;
  let note: string;
  let tooLarge = false;
  if (area.kind === "local") {
    const w = (area.max[0] - area.min[0]).toFixed(1);
    const h = (area.max[1] - area.min[1]).toFixed(1);
    note = `Area ${w} m × ${h} m · ${picked}`;
  } else {
    const { bounds } = area;
    tooLarge = isOsmBboxTooLarge(bounds);
    const latSpan = (bounds.north - bounds.south).toFixed(4);
    const lngSpan = (bounds.east - bounds.west).toFixed(4);
    note = tooLarge
      ? `Area is larger than ${MAX_OSM_BBOX_SPAN_DEG}° per side. Select a smaller area.`
      : `Area ${latSpan}° × ${lngSpan}° · ${picked}`;
  }

  return (
    <div className="ss-area-bar" role="region" aria-label="Selected area">
      <span className={`ss-area-bar-note${tooLarge ? " is-error" : ""}`}>
        {note}
      </span>
      <button
        type="button"
        className="ss-area-bar-btn"
        onClick={() => clearAreaSelection()}
      >
        Cancel
      </button>
    </div>
  );
}
