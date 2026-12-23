// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useState } from "react";
import { useAppToast } from "../components/ToastProvider";
import { MAX_OSM_BBOX_SPAN_DEG, isOsmBboxTooLarge } from "../lib/geoCoords";
import { api, errorMessage } from "../lib/rest";
import { childCardFromRest } from "../lib/sceneEntityCards";
import type { SceneChildBootstrap } from "../scene/types";
import { useViewportStore } from "./store";

type AreaSelectBarProps = {
  sceneId: string;
  authToken: string;
  onChildCreated?: (child: SceneChildBootstrap) => void;
};

const MOVED_LABELS: [string, string][] = [
  ["regions", "region"],
  ["tripwires", "tripwire"],
  ["sensors", "sensor"],
  ["cameras", "camera"],
];

function movedSummary(moved: Record<string, number>): string {
  const parts = MOVED_LABELS.filter(([key]) => moved[key] > 0).map(
    ([key, label]) => `${moved[key]} ${label}${moved[key] === 1 ? "" : "s"}`,
  );
  return parts.length ? ` (moved ${parts.join(", ")})` : "";
}

/**
 * Bar shown after a Select-area drag: the box size and how many regions and
 * tripwires it selected (Delete removes them). On a geospatial scene the
 * Analytics > Region and Tripwire Auto buttons then suggest OSM ROIs and
 * tripwires for just this box. Create child scene turns the box into a child
 * scene. By default the regions, tripwires, sensors, and cameras inside the box
 * move to the child; clear "Move elements" to only place an empty child. Cancel
 * or Esc clears the box.
 */
export function AreaSelectBar({
  sceneId,
  authToken,
  onChildCreated,
}: AreaSelectBarProps) {
  const area = useViewportStore((s) => s.areaSelection);
  const selectedCount = useViewportStore((s) => s.selectedIds.length);
  const clearAreaSelection = useViewportStore((s) => s.clearAreaSelection);
  const [childName, setChildName] = useState("");
  const [moveElements, setMoveElements] = useState(true);
  const [creating, setCreating] = useState(false);
  const toast = useAppToast();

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
      ? `Area is larger than ${MAX_OSM_BBOX_SPAN_DEG}° per side, so OSM suggestions are unavailable.`
      : `Area ${latSpan}° × ${lngSpan}° · ${picked}`;
  }

  const name = childName.trim();
  const canCreate = name !== "" && !creating;

  const onCreateChild = async () => {
    if (!canCreate) {
      return;
    }
    setCreating(true);
    try {
      const result = await api.createChildFromArea(authToken, sceneId, {
        name,
        min: area.min,
        max: area.max,
        move_elements: moveElements,
      });
      toast.show(
        `Created child scene ${name}${movedSummary(result.moved)}`,
        "ok",
      );
      const row = await api.getChild(authToken, result.child).catch(() => null);
      const card = row ? childCardFromRest(row, []) : null;
      if (card) {
        onChildCreated?.(card);
      }
      setChildName("");
      clearAreaSelection();
    } catch (err) {
      toast.show(errorMessage(err, "Couldn't create the child scene"), "bad");
    } finally {
      setCreating(false);
    }
  };

  return (
    <div className="ss-area-bar" role="region" aria-label="Selected area">
      <span className={`ss-area-bar-note${tooLarge ? " is-error" : ""}`}>
        {note}
      </span>
      <input
        type="text"
        className="ss-area-bar-input"
        placeholder="Child scene name"
        aria-label="Child scene name"
        value={childName}
        maxLength={150}
        disabled={creating}
        onChange={(e) => setChildName(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            void onCreateChild();
          }
        }}
      />
      <label className="ss-area-bar-check">
        <input
          type="checkbox"
          checked={moveElements}
          disabled={creating}
          onChange={(e) => setMoveElements(e.target.checked)}
        />
        Move elements
      </label>
      <button
        type="button"
        className="ss-area-bar-btn"
        disabled={!canCreate}
        onClick={() => void onCreateChild()}
      >
        {creating ? "Creating…" : "Create child scene"}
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
