// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useState } from "react";
import { useAppToast } from "../components/ToastProvider";
import { MAX_OSM_BBOX_SPAN_DEG, isOsmBboxTooLarge } from "../lib/geoCoords";
import { suggestOsmRois } from "../lib/osmRoi";
import { OsmTripwireDialog } from "./OsmTripwireDialog";
import { useViewportStore } from "./store";

interface AreaSelectBarProps {
  sceneId: string;
  authToken: string;
  /** Same reason that disables Generate > OSM; blocks the confirm action. */
  osmRoiDisabledReason?: string | null;
}

/**
 * Bar shown after a Select-area drag. On a geospatial scene, "Suggest ROIs in
 * area" requests OSM ROI previews and "Suggest tripwires in area" opens the
 * tripwire dialog for the lon/lat box. On any scene the regions and tripwires
 * inside, plus GLB layers, are selected (Delete removes the regions and
 * tripwires). Cancel or Esc clears the box, and it clears itself once the
 * action is done.
 */
export function AreaSelectBar({
  sceneId,
  authToken,
  osmRoiDisabledReason = null,
}: AreaSelectBarProps) {
  const toast = useAppToast();
  const area = useViewportStore((s) => s.areaSelection);
  const selectedCount = useViewportStore((s) => s.selectedIds.length);
  const clearAreaSelection = useViewportStore((s) => s.clearAreaSelection);
  const [busy, setBusy] = useState(false);
  const [tripwireDialogOpen, setTripwireDialogOpen] = useState(false);

  if (!area) {
    return null;
  }

  const picked = `${selectedCount} selected`;
  if (area.kind === "local") {
    const w = (area.max[0] - area.min[0]).toFixed(1);
    const h = (area.max[1] - area.min[1]).toFixed(1);
    return (
      <div className="ss-area-bar" role="region" aria-label="Selected area">
        <span className="ss-area-bar-note">
          {`Area ${w} m × ${h} m · ${picked}`}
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

  const bounds = area.bounds;
  const tooLarge = isOsmBboxTooLarge(bounds);
  const latSpan = (bounds.north - bounds.south).toFixed(4);
  const lngSpan = (bounds.east - bounds.west).toFixed(4);
  const reason =
    osmRoiDisabledReason || (!authToken ? "Sign in required" : null);
  const blockedMessage = tooLarge
    ? `Area is larger than ${MAX_OSM_BBOX_SPAN_DEG}° per side. Select a smaller area.`
    : null;

  const onSuggest = async () => {
    if (busy || reason || tooLarge) {
      return;
    }
    setBusy(true);
    try {
      const result = await suggestOsmRois(authToken, sceneId, bounds);
      toast.show(result.message, result.ok ? "ok" : "bad");
      if (result.ok) {
        clearAreaSelection();
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="ss-area-bar" role="region" aria-label="Selected area">
      <span className={`ss-area-bar-note${tooLarge ? " is-error" : ""}`}>
        {blockedMessage ?? `Area ${latSpan}° × ${lngSpan}° · ${picked}`}
      </span>
      <button
        type="button"
        className="ss-area-bar-btn is-primary"
        disabled={busy || Boolean(reason) || tooLarge}
        title={reason ?? blockedMessage ?? undefined}
        onClick={() => void onSuggest()}
      >
        {busy ? "Suggesting…" : "Suggest ROIs in area"}
      </button>
      <button
        type="button"
        className="ss-area-bar-btn"
        disabled={Boolean(reason) || tooLarge}
        title={reason ?? blockedMessage ?? undefined}
        onClick={() => setTripwireDialogOpen(true)}
      >
        Suggest tripwires in area
      </button>
      <button
        type="button"
        className="ss-area-bar-btn"
        onClick={() => clearAreaSelection()}
      >
        Cancel
      </button>
      <OsmTripwireDialog
        open={tripwireDialogOpen}
        sceneId={sceneId}
        authToken={authToken}
        bbox={bounds}
        onClose={() => setTripwireDialogOpen(false)}
        onDone={() => clearAreaSelection()}
      />
    </div>
  );
}
