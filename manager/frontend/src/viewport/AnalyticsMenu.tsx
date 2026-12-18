// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useState } from "react";
import { useAppToast } from "../components/ToastProvider";
import { suggestOsmRois } from "../lib/osmRoi";
import { getViewportState, useViewportStore } from "./store";
import { ANALYTICS_TOOLS } from "./tools";
import type { ToolId } from "./types";

type Props = {
  activeTool: ToolId;
  onPick: (id: ToolId) => void;
  sceneId: string;
  authToken: string;
  /** Set when OSM ROI suggestions are unavailable for this scene. */
  osmRoiDisabledReason?: string | null;
};

/**
 * Blue "Auto" pill on the Region row: suggests ROIs from OSM, limited to the
 * Select-area box when one is drawn, otherwise for the whole map. Rendered
 * only on a georeferenced scene with an OSM provider configured.
 */
function RegionAutoButton({
  sceneId,
  authToken,
  osmRoiDisabledReason,
}: Pick<Props, "sceneId" | "authToken" | "osmRoiDisabledReason">) {
  const toast = useAppToast();
  const [busy, setBusy] = useState(false);
  const geoLoaded = useViewportStore((s) => s.geoLoaded);
  const geoTrs = useViewportStore((s) => s.geoTrs);
  const area = useViewportStore((s) => s.areaSelection);
  if (!sceneId || !authToken || osmRoiDisabledReason || !geoLoaded || !geoTrs) {
    return null;
  }
  const bounds = area?.kind === "geo" ? area.bounds : null;
  const run = async () => {
    if (busy) {
      return;
    }
    setBusy(true);
    try {
      const result = await suggestOsmRois(authToken, sceneId, bounds);
      toast.show(result.message, result.ok ? "ok" : "bad");
      if (result.ok && bounds) {
        getViewportState().clearAreaSelection();
      }
    } catch (e) {
      toast.show(
        e instanceof Error ? e.message : "Auto generate failed",
        "bad",
      );
    } finally {
      setBusy(false);
    }
  };
  return (
    <button
      type="button"
      role="menuitem"
      className="ss-flyout-auto"
      aria-disabled={busy}
      title={
        bounds
          ? "Auto-generate regions from OpenStreetMap in the selected area"
          : "Auto-generate regions from OpenStreetMap for the whole map"
      }
      onClick={() => void run()}
    >
      <i
        className={`bi ${busy ? "bi-arrow-repeat" : "bi-magic"}`}
        aria-hidden="true"
      />
      <span>{busy ? "Generating..." : bounds ? "Auto (area)" : "Auto"}</span>
    </button>
  );
}

/**
 * One rail button for the analytics creation tools (region, tripwire). Hover
 * or keyboard focus opens a flyout to pick one; clicking the button re-arms
 * the last picked tool. G / T shortcuts still arm the tools directly.
 */
export function AnalyticsMenu({
  activeTool,
  onPick,
  sceneId,
  authToken,
  osmRoiDisabledReason,
}: Props) {
  const active = ANALYTICS_TOOLS.find((t) => t.id === activeTool);
  const [lastId, setLastId] = useState<ToolId>(ANALYTICS_TOOLS[0].id);
  useEffect(() => {
    if (active) {
      setLastId(active.id);
    }
  }, [active]);
  const shown =
    active ??
    ANALYTICS_TOOLS.find((t) => t.id === lastId) ??
    ANALYTICS_TOOLS[0];

  return (
    <div className="ss-flyout">
      <button
        type="button"
        className={`ss-tool-btn ss-flyout-trigger${active ? " on" : ""}`}
        aria-haspopup="menu"
        aria-label="Analytics"
        aria-pressed={Boolean(active)}
        onClick={() => onPick(shown.id)}
      >
        <i className={`bi ${shown.icon}`} aria-hidden="true" />
      </button>
      <div className="ss-flyout-panel" role="menu" aria-label="Analytics">
        <span className="ss-flyout-title">Analytics</span>
        {ANALYTICS_TOOLS.map((t) => (
          <div key={t.id} className="ss-flyout-row">
            <button
              type="button"
              role="menuitemradio"
              aria-checked={activeTool === t.id}
              className={`ss-flyout-item${activeTool === t.id ? " on" : ""}`}
              title={t.hint}
              onClick={() => onPick(t.id)}
            >
              <i className={`bi ${t.icon}`} aria-hidden="true" />
              <span>{t.label}</span>
              <span className="ss-flyout-shortcut">({t.shortcut})</span>
            </button>
            {t.id === "region" ? (
              <RegionAutoButton
                sceneId={sceneId}
                authToken={authToken}
                osmRoiDisabledReason={osmRoiDisabledReason}
              />
            ) : null}
          </div>
        ))}
      </div>
    </div>
  );
}
