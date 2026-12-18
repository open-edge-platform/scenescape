// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useState } from "react";
import { useAppToast } from "../components/ToastProvider";
import { suggestOsmRois } from "../lib/osmRoi";
import { OsmTripwireDialog } from "./OsmTripwireDialog";
import { useViewportStore } from "./store";

type GenerateResult = { ok: boolean; message: string };

type GenerateItem = {
  id: string;
  label: string;
  icon: string;
  /** Set when the action is unavailable; shown as the item tooltip. */
  disabledReason: string | null;
  /** `null` means a dialog took over, so no toast is shown. */
  run: () => Promise<GenerateResult | null>;
};

type Props = {
  sceneId: string;
  authToken: string;
  /** Set when OSM ROI suggestions are unavailable for this scene. */
  osmRoiDisabledReason?: string | null;
};

type BuildArgs = Props & {
  geoLoaded: boolean;
  geoTrs: number[][] | null;
  openTripwireDialog: () => void;
};

/**
 * Whole-map automatic setup actions. Add future generators as more entries
 * here; the flyout renders whatever this list returns.
 */
function buildGenerateItems({
  sceneId,
  authToken,
  osmRoiDisabledReason,
  geoLoaded,
  geoTrs,
  openTripwireDialog,
}: BuildArgs): GenerateItem[] {
  const notReady = !sceneId || !authToken ? "Scene is not ready" : null;
  // OSM ways are placed through the scene's geo transform, so the map must be
  // loaded and georeferenced before suggestions can be placed correctly.
  const geoReason = !geoLoaded
    ? "Scene map is still loading"
    : !geoTrs
      ? "Scene has no geospatial transform"
      : null;
  const osmReason = osmRoiDisabledReason || notReady || geoReason;
  return [
    {
      id: "osm-rois",
      label: "Suggest ROIs from OSM",
      icon: "bi-map",
      disabledReason: osmReason,
      run: () => suggestOsmRois(authToken, sceneId),
    },
    {
      id: "osm-tripwires",
      label: "Suggest tripwires from OSM",
      icon: "bi-signpost-split",
      disabledReason: osmReason,
      run: () => {
        openTripwireDialog();
        return Promise.resolve(null);
      },
    },
  ];
}

/**
 * Setup-only "Generate" flyout on the tool rail. Opens on hover or keyboard
 * focus; actions apply to the whole map.
 */
export function GenerateMenu(props: Props) {
  const toast = useAppToast();
  const [busyId, setBusyId] = useState<string | null>(null);
  const geoLoaded = useViewportStore((s) => s.geoLoaded);
  const geoTrs = useViewportStore((s) => s.geoTrs);
  const [tripwireDialogOpen, setTripwireDialogOpen] = useState(false);
  const items = buildGenerateItems({
    ...props,
    geoLoaded,
    geoTrs,
    openTripwireDialog: () => setTripwireDialogOpen(true),
  });

  const runItem = async (item: GenerateItem) => {
    if (busyId || item.disabledReason) {
      return;
    }
    setBusyId(item.id);
    try {
      const result = await item.run();
      if (result) {
        toast.show(result.message, result.ok ? "ok" : "bad");
      }
    } catch (e) {
      toast.show(e instanceof Error ? e.message : "Generate failed", "bad");
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="ss-gen">
      <button
        type="button"
        className="ss-tool-btn ss-gen-trigger"
        aria-haspopup="menu"
        aria-label="Generate"
        title="Generate"
      >
        <i className="bi bi-gear" aria-hidden="true" />
      </button>
      <div className="ss-gen-panel" role="menu" aria-label="Generate">
        <span className="ss-gen-title">Generate</span>
        {items.map((item) => {
          const busy = busyId === item.id;
          return (
            <button
              key={item.id}
              type="button"
              role="menuitem"
              className="ss-gen-item"
              aria-disabled={Boolean(item.disabledReason) || busyId !== null}
              title={item.disabledReason ?? item.label}
              onClick={() => void runItem(item)}
            >
              <i
                className={`bi ${busy ? "bi-arrow-repeat" : item.icon}`}
                aria-hidden="true"
              />
              <span>{busy ? "Generating..." : item.label}</span>
            </button>
          );
        })}
      </div>
      <OsmTripwireDialog
        open={tripwireDialogOpen}
        sceneId={props.sceneId}
        authToken={props.authToken}
        onClose={() => setTripwireDialogOpen(false)}
      />
    </div>
  );
}
