// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useState } from "react";
import { useAppToast } from "../components/ToastProvider";
import {
  MAX_OSM_BBOX_SPAN_DEG,
  isOsmBboxTooLarge,
  type GeoBounds,
} from "../lib/geoCoords";
import { suggestOsmRois } from "../lib/osmRoi";
import { useUiVariant } from "../lib/uiVariants";
import { OsmTripwireDialog } from "./OsmTripwireDialog";
import { useViewportStore } from "./store";

interface AreaSelectBarProps {
  sceneId: string;
  authToken: string;
  /** Blocks the suggest buttons of the `generate` variant. */
  osmRoiDisabledReason?: string | null;
}

/** Area-scoped suggest buttons of the `generate` variant. */
function AreaSuggestButtons({
  sceneId,
  authToken,
  osmRoiDisabledReason,
  bounds,
  tooLarge,
}: AreaSelectBarProps & { bounds: GeoBounds; tooLarge: boolean }) {
  const toast = useAppToast();
  const clearAreaSelection = useViewportStore((s) => s.clearAreaSelection);
  const [busy, setBusy] = useState(false);
  const [tripwireDialogOpen, setTripwireDialogOpen] = useState(false);
  const reason =
    osmRoiDisabledReason || (!authToken ? "Sign in required" : null);
  const blocked = Boolean(reason) || tooLarge;

  const onSuggest = async () => {
    if (busy || blocked) {
      return;
    }
    setBusy(true);
    try {
      const result = await suggestOsmRois(authToken, sceneId, bounds);
      toast.show(result.message, result.ok ? "ok" : "bad");
      if (result.ok) {
        clearAreaSelection();
      }
    } catch (e) {
      toast.show(e instanceof Error ? e.message : "Suggest failed", "bad");
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <button
        type="button"
        className="ss-area-bar-btn is-primary"
        disabled={busy || blocked}
        title={reason ?? undefined}
        onClick={() => void onSuggest()}
      >
        {busy ? "Suggesting…" : "Suggest ROIs in area"}
      </button>
      <button
        type="button"
        className="ss-area-bar-btn"
        disabled={blocked}
        title={reason ?? undefined}
        onClick={() => setTripwireDialogOpen(true)}
      >
        Suggest tripwires in area
      </button>
      <OsmTripwireDialog
        open={tripwireDialogOpen}
        sceneId={sceneId}
        authToken={authToken}
        bbox={bounds}
        onClose={() => setTripwireDialogOpen(false)}
        onDone={() => clearAreaSelection()}
      />
    </>
  );
}

/**
 * Bar shown after a Select-area drag: the box size and how many regions and
 * tripwires it selected (Delete removes them). On a geospatial scene the
 * Analytics > Region and Tripwire Auto buttons then suggest OSM ROIs and
 * tripwires for just this box; the `generate` variant adds Suggest buttons
 * here instead. Cancel or Esc clears the box.
 */
export function AreaSelectBar(props: AreaSelectBarProps) {
  const area = useViewportStore((s) => s.areaSelection);
  const selectedCount = useViewportStore((s) => s.selectedIds.length);
  const clearAreaSelection = useViewportStore((s) => s.clearAreaSelection);
  const autoVariant = useUiVariant("auto");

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
      {/* ui-variant: auto */}
      {autoVariant === "generate" && area.kind === "geo" ? (
        <AreaSuggestButtons
          {...props}
          bounds={area.bounds}
          tooLarge={tooLarge}
        />
      ) : null}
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
