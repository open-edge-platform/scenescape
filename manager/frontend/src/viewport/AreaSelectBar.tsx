// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useState } from "react";
import { useAppToast } from "../components/ToastProvider";
import {
  MAX_OSM_BBOX_SPAN_DEG,
  isOsmBboxTooLarge,
} from "../lib/geoCoords";
import { suggestOsmRois } from "../lib/osmRoi";
import { useViewportStore } from "./store";

interface AreaSelectBarProps {
  sceneId: string;
  authToken: string;
  /** Same reason that disables Generate > OSM; blocks the confirm action. */
  osmRoiDisabledReason?: string | null;
}

/**
 * Confirm bar shown after a Select-area drag. "Suggest ROIs in area" requests
 * OSM ROI previews for the selected lon/lat box; Cancel or Esc clears it.
 */
export function AreaSelectBar({
  sceneId,
  authToken,
  osmRoiDisabledReason = null,
}: AreaSelectBarProps) {
  const toast = useAppToast();
  const area = useViewportStore((s) => s.areaSelection);
  const clearAreaSelection = useViewportStore((s) => s.clearAreaSelection);
  const [busy, setBusy] = useState(false);

  if (!area) {
    return null;
  }

  const tooLarge = isOsmBboxTooLarge(area);
  const latSpan = (area.north - area.south).toFixed(4);
  const lngSpan = (area.east - area.west).toFixed(4);
  const reason = osmRoiDisabledReason || (!authToken ? "Sign in required" : null);
  const blockedMessage = tooLarge
    ? `Area is larger than ${MAX_OSM_BBOX_SPAN_DEG}° per side. Select a smaller area.`
    : null;

  const onSuggest = async () => {
    if (busy || reason || tooLarge) {
      return;
    }
    setBusy(true);
    try {
      const result = await suggestOsmRois(authToken, sceneId, area);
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
        {blockedMessage ?? `Area ${latSpan}° × ${lngSpan}°`}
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
        onClick={() => clearAreaSelection()}
      >
        Cancel
      </button>
    </div>
  );
}
