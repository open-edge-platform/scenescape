// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useState } from "react";
import { useAppToast } from "../components/ToastProvider";
import { addOsmRoiPreviews, fetchOsmRoiPreviews } from "../lib/osmRoi";

type GenerateResult = { ok: boolean; message: string };

type GenerateItem = {
  id: string;
  label: string;
  icon: string;
  /** Set when the action is unavailable; shown as the item tooltip. */
  disabledReason: string | null;
  run: () => Promise<GenerateResult>;
};

type Props = {
  sceneId: string;
  authToken: string;
  /** Set when OSM ROI suggestions are unavailable for this scene. */
  osmRoiDisabledReason?: string | null;
};

/**
 * Whole-map automatic setup actions. Add future generators as more entries
 * here; the flyout renders whatever this list returns.
 */
function buildGenerateItems({
  sceneId,
  authToken,
  osmRoiDisabledReason,
}: Props): GenerateItem[] {
  const notReady = !sceneId || !authToken ? "Scene is not ready" : null;
  return [
    {
      id: "osm-rois",
      label: "Suggest ROIs from OSM",
      icon: "bi-map",
      disabledReason: osmRoiDisabledReason || notReady,
      run: async () => {
        const response = await fetchOsmRoiPreviews(authToken, sceneId);
        const count = addOsmRoiPreviews(response);
        return count > 0
          ? {
              ok: true,
              message: `Added ${count} OSM ROI${count === 1 ? "" : "s"}`,
            }
          : { ok: false, message: "No OSM ROIs found for this map" };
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
  const items = buildGenerateItems(props);

  const runItem = async (item: GenerateItem) => {
    if (busyId || item.disabledReason) {
      return;
    }
    setBusyId(item.id);
    try {
      const result = await item.run();
      toast.show(result.message, result.ok ? "ok" : "bad");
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
    </div>
  );
}
