// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import {
  useEffect,
  useState,
  useSyncExternalStore,
  type MouseEvent,
} from "react";
import { persistGeometry } from "../lib/legacyBridge";
import { addOsmRoiPreviews, fetchOsmRoiPreviews } from "../lib/osmRoi";
import {
  beginSelectArea,
  clearSelectionArea,
  getAreaSelectSnapshot,
  getSelectionBoundsMeters,
  subscribeAreaSelect,
} from "./map/areaSelect";
import { useAppToast } from "../components/ToastProvider";
import type { RestError } from "../lib/rest";
import "./TabToolbar.css";

type Props = {
  activeTab: string;
  isSuperuser: boolean;
  sceneId?: string;
  authToken?: string;
  /** Why OSM suggestions are unavailable for this scene; null/undefined when enabled. */
  osmRoiDisabledReason?: string | null;
};

function onPersistGeometry(ev: MouseEvent): void {
  ev.preventDefault();
  ev.stopPropagation();
  void persistGeometry();
}

function HelpButton({
  id,
  modalId,
  title,
}: {
  id: string;
  modalId: string;
  title: string;
}) {
  return (
    <button
      type="button"
      className="scene-detail-help"
      id={id}
      data-toggle="modal"
      data-target={`#${modalId}`}
      title={title}
      aria-label={title}
    >
      <i className="bi bi-question-circle" aria-hidden="true" />
    </button>
  );
}

function LiveToggle({
  id,
  labelId,
  label,
  title,
}: {
  id: string;
  labelId: string;
  label: string;
  title: string;
}) {
  return (
    <div className="custom-control custom-switch switch scene-detail-live-toggle">
      <input
        type="checkbox"
        className="custom-control-input"
        id={id}
        aria-labelledby={labelId}
      />
      <label
        className="custom-control-label"
        htmlFor={id}
        title={title}
        id={labelId}
      >
        {label}
      </label>
    </div>
  );
}

/**
 * Active-tab toolbar controls with stable DOM ids for sscape.js handlers.
 * Dirty state comes from ss-roi-dirty / ss-trip-dirty events only.
 */
export function TabToolbar({
  activeTab,
  isSuperuser,
  sceneId = "",
  authToken = "",
  osmRoiDisabledReason = null,
}: Props) {
  const toast = useAppToast();
  const [roiDirty, setRoiDirty] = useState(false);
  const [tripDirty, setTripDirty] = useState(false);
  const [osmBusy, setOsmBusy] = useState(false);
  const area = useSyncExternalStore(subscribeAreaSelect, getAreaSelectSnapshot);

  const suggestRoisFromOsm = async () => {
    setOsmBusy(true);
    try {
      const selection = getSelectionBoundsMeters();
      const preview = await fetchOsmRoiPreviews(authToken, sceneId, selection);
      const added = addOsmRoiPreviews(preview);
      if (selection && added) {
        clearSelectionArea();
      }
      toast.show(
        added
          ? `${added} OSM ROI(s) added. Adjust them, then save.`
          : selection
            ? "No OSM ROIs found in the selected area."
            : "No OSM ROIs found in the map bounding box.",
        added ? "ok" : "info",
      );
    } catch (err) {
      toast.show(
        (err as RestError).message || "OSM ROI suggestion failed",
        "bad",
      );
    } finally {
      setOsmBusy(false);
    }
  };

  useEffect(() => {
    const onRoi = (ev: Event) => {
      setRoiDirty(Boolean((ev as CustomEvent<boolean>).detail));
    };
    const onTrip = (ev: Event) => {
      setTripDirty(Boolean((ev as CustomEvent<boolean>).detail));
    };
    window.addEventListener("ss-roi-dirty", onRoi);
    window.addEventListener("ss-trip-dirty", onTrip);
    return () => {
      window.removeEventListener("ss-roi-dirty", onRoi);
      window.removeEventListener("ss-trip-dirty", onTrip);
    };
  }, []);

  return (
    <div className="ss-tab-toolbar-inner" data-active-tab={activeTab}>
      {activeTab === "cameras" ? (
        <>
          <HelpButton
            id="camera-help"
            modalId="cameraHelpModal"
            title="How cameras work in this scene"
          />
          <LiveToggle
            id="live-view"
            labelId="live-view-label"
            label="Live View"
            title="Toggle Live View"
          />
          {isSuperuser ? (
            <a
              className="btn btn-primary btn-sm"
              id="new-camera"
              title="Add a new camera"
              href="?ss=cam-create"
            >
              + New Camera
            </a>
          ) : null}
        </>
      ) : null}

      {activeTab === "sensors" ? (
        <>
          <HelpButton
            id="sensor-help"
            modalId="sensorHelpModal"
            title="How sensors work in this scene"
          />
          {isSuperuser ? (
            <a
              className="btn btn-primary btn-sm"
              id="new-sensor"
              title="Add a new sensor"
              href="?ss=sensor-create"
            >
              + New Sensor
            </a>
          ) : null}
        </>
      ) : null}

      {activeTab === "regions" ? (
        <>
          <HelpButton
            id="roi-help"
            modalId="roiHelpModal"
            title="How regions of interest work"
          />
          {isSuperuser ? (
            <>
              <button
                type="button"
                className="btn btn-primary btn-sm"
                id="new-roi"
                title="Create a new region"
              >
                + New Region
              </button>
              <button
                type="button"
                className={`btn btn-sm ${area.bounds || area.armed ? "btn-primary" : "btn-secondary"}`}
                id="select-roi-area"
                title={
                  area.bounds
                    ? "Selection active; + New Region makes a rectangular ROI, Backspace deletes ROIs inside, OSM suggestions are scoped here"
                    : "Drag a rectangle to scope OSM suggestions, create a rectangular ROI via + New Region, or Backspace-delete ROIs inside"
                }
                aria-pressed={Boolean(area.bounds || area.armed)}
                onClick={beginSelectArea}
              >
                {area.armed ? "Drag on map…" : "Select Area"}
              </button>
              {area.bounds || area.armed ? (
                <button
                  type="button"
                  className="btn btn-outline-secondary btn-sm"
                  id="clear-roi-area"
                  title="Clear the selected area"
                  onClick={clearSelectionArea}
                >
                  Clear area
                </button>
              ) : null}
              <button
                type="button"
                className="btn btn-outline-primary btn-sm"
                id="generateRoisBtn"
                title={
                  osmRoiDisabledReason ||
                  "Suggest regions from OpenStreetMap roads and footways"
                }
                disabled={Boolean(osmRoiDisabledReason) || osmBusy}
                onClick={() => void suggestRoisFromOsm()}
              >
                {osmBusy ? "Suggesting…" : "Suggest ROIs with OSM"}
              </button>
              <button
                type="button"
                className={`btn btn-sm btn-primary${roiDirty ? " ss-save-dirty" : " ss-save-clean"}`}
                id="save-rois"
                title={roiDirty ? "Save unsaved changes" : "No unsaved changes"}
                disabled={!roiDirty}
                aria-disabled={roiDirty ? "false" : "true"}
                onClick={onPersistGeometry}
              >
                Save
              </button>
            </>
          ) : null}
        </>
      ) : null}

      {activeTab === "tripwires" ? (
        <>
          <HelpButton
            id="tripwire-help"
            modalId="tripwireHelpModal"
            title="How tripwires work"
          />
          {isSuperuser ? (
            <>
              <button
                type="button"
                className="btn btn-primary btn-sm"
                id="new-tripwire"
                title="Create a new tripwire"
              >
                + New Tripwire
              </button>
              <button
                type="button"
                className={`btn btn-sm btn-primary${tripDirty ? " ss-save-dirty" : " ss-save-clean"}`}
                id="save-trips"
                title={
                  tripDirty ? "Save unsaved changes" : "No unsaved changes"
                }
                disabled={!tripDirty}
                aria-disabled={tripDirty ? "false" : "true"}
                onClick={onPersistGeometry}
              >
                Save
              </button>
            </>
          ) : null}
        </>
      ) : null}

      {activeTab === "children" ? (
        <>
          <HelpButton
            id="children-help"
            modalId="childrenHelpModal"
            title="How child scenes work"
          />
          {isSuperuser ? (
            <a
              className="btn btn-primary btn-sm"
              id="new-child"
              title="Add a new child scene"
              href="?ss=child-create"
            >
              + Link Child
            </a>
          ) : null}
        </>
      ) : null}
    </div>
  );
}
