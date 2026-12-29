// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useMemo, useRef, useState } from "react";
import Stats from "three/addons/libs/stats.module.js";
import { useAppToast } from "../components/ToastProvider";
import { Button } from "../components/Button";
import { LoadingOverlay } from "../components/LoadingOverlay";
import { saveAllDirtyEntities } from "../lib/entityPersist";
import { useUiVariant } from "../lib/uiVariants";
import type {
  SceneCameraBootstrap,
  SceneChildBootstrap,
  SceneSensorBootstrap,
} from "../scene/types";
import { CalibrateFeedPane } from "./calibrate/CalibrateFeedPane";
import { CalibrateWizard } from "./calibrate/CalibrateWizard";
import { useCalibrateStore } from "./calibrate/calibrateStore";
import { useCalibrateSession } from "./calibrate/useCalibrateSession";
import { AreaSelectBar } from "./AreaSelectBar";
import { GenerateMenu } from "./GenerateMenu";
import { useViewportEntities } from "./entities";
import { AnalyticsMenu } from "./AnalyticsMenu";
import { useViewportMarks } from "./marks";
import { countDirtyPersistable, usePersistStore } from "./persistStore";
import { usePointCloudLayer } from "./pointCloud/usePointCloudLayer";
import { attachMarkRenderer } from "./renderMarks";
import { RegionMergeBar } from "./RegionMergeBar";
import { useLiveCameraProjection } from "./useLiveCameraProjection";
import { useRegionVertexEdit } from "./useRegionVertexEdit";
import { useGlbLayers } from "./useGlbLayers";
import { useMapSeeThrough } from "./useMapSeeThrough";
import { useSceneMap } from "./useSceneMap";
import { getViewportState, useViewportStore } from "./store";
import { ANALYTICS_TOOLS, TOOLS, entityCanScale } from "./tools";
import type { ToolId } from "./types";
import { useViewportTools } from "./useViewportTools";
import { ViewportMenuBar, ViewportPoweredBy } from "./ViewportMenuBar";
import {
  ViewportOptionsBar,
  type SceneChromeActions,
} from "./ViewportOptionsBar";
import { VariantsPanel } from "./VariantsPanel";
import { VisualizeBar } from "./visualize/VisualizeBar";
import { VisualizeFeedPane } from "./visualize/VisualizeFeedPane";
import { useVisualizeStore } from "./visualize/visualizeStore";
import "./viewport.css";
import "./calibrate/CalibrateWizard.css";
import {
  createViewportWorld,
  type ViewportTheme,
  type ViewportWorld,
} from "./world";

/**
 * Single-pane 3D viewport (Phase 1.1 foundation, Phase 1.2 tools).
 *
 * Z-up world matching the Scenescape domain. Composition:
 * - `useViewportMarks` feeds live tracked-object marks from the frozen
 *   `ss-scene-objects` event into the store;
 * - `attachMarkRenderer` draws them imperatively;
 * - `useViewportEntities` seeds regions/tripwires (geometry model), syncs
 *   cameras/sensors/children when those lists change, and reconciles meshes;
 * - `useViewportTools` wires selection, the TransformControls gizmo,
 *   creation gestures, and keyboard shortcuts.
 * React never re-renders per frame.
 */

interface SceneViewportProps {
  /** Omit or empty for the home empty-scene shell (orbit only). */
  sceneId?: string | null;
  sceneName?: string;
  mapUrl?: string | null;
  mapScale?: number | null;
  assetMarkColors?: Record<string, string>;
  cameras?: SceneCameraBootstrap[];
  sensors?: SceneSensorBootstrap[];
  children?: SceneChildBootstrap[];
  authToken: string;
  onOpenLibrary?: () => void;
  onOpenScene?: () => void;
  onOpenCameras?: () => void;
  onOpenSensors?: () => void;
  onOpenPipelines?: () => void;
  mode?: "live" | "replay";
  onModeChange?: (mode: "live" | "replay") => void;
  /** Scene-agnostic MQTT pill on the app menu bar. */
  mqttConnected?: boolean | null;
  /** Scene name / export / edit / delete / rate on the options bar. */
  sceneChrome?: SceneChromeActions | null;
  /**
   * When false, parent owns ViewportMenuBar + ViewportOptionsBar (full-bleed
   * chrome above the Outliner dock). Default true for home / standalone.
   */
  showTopChrome?: boolean;
  /** Show Calibrate on the Live visualize bar. */
  isSuperuser?: boolean;
  /** Set when OSM ROI suggestions are unavailable; hides the Region Auto button. */
  osmRoiDisabledReason?: string | null;
}

function readTheme(): ViewportTheme {
  return document.documentElement.dataset.theme === "light" ? "light" : "dark";
}

function useTheme(): ViewportTheme {
  const [theme, setTheme] = useState<ViewportTheme>(readTheme);
  useEffect(() => {
    const mo = new MutationObserver(() => setTheme(readTheme()));
    mo.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme"],
    });
    return () => mo.disconnect();
  }, []);
  return theme;
}

function ToolHeader({
  sceneId,
  authToken,
  cameras,
  sensors,
  osmRoiDisabledReason,
}: {
  sceneId: string;
  authToken: string;
  cameras: SceneCameraBootstrap[];
  sensors: SceneSensorBootstrap[];
  osmRoiDisabledReason?: string | null;
}) {
  const toast = useAppToast();
  const autoVariant = useUiVariant("auto");
  const activeTool = useViewportStore((s) => s.activeTool);
  const setTool = useViewportStore((s) => s.setTool);
  const canUndo = useViewportStore((s) => s.past.length > 0);
  const canRedo = useViewportStore((s) => s.future.length > 0);
  const undo = useViewportStore((s) => s.undo);
  const redo = useViewportStore((s) => s.redo);
  const entities = useViewportStore((s) => s.entities);
  const selected = useViewportStore((s) =>
    s.selectedId ? s.entities[s.selectedId] : undefined,
  );
  const scaleEnabled = entityCanScale(selected);
  const geoLoaded = useViewportStore((s) => s.geoLoaded);
  // The box is lon/lat on geospatial scenes and scene meters otherwise.
  const selectEnabled = geoLoaded;
  const baselines = usePersistStore((s) => s.baselines);
  const [roiDirty, setRoiDirty] = useState(false);
  const [tripDirty, setTripDirty] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    const onRoi = (e: Event) =>
      setRoiDirty(Boolean((e as CustomEvent<boolean>).detail));
    const onTrip = (e: Event) =>
      setTripDirty(Boolean((e as CustomEvent<boolean>).detail));
    window.addEventListener("ss-roi-dirty", onRoi);
    window.addEventListener("ss-trip-dirty", onTrip);
    return () => {
      window.removeEventListener("ss-roi-dirty", onRoi);
      window.removeEventListener("ss-trip-dirty", onTrip);
    };
  }, []);

  const entityDirtyCount = useMemo(
    () => countDirtyPersistable(),
    [entities, baselines],
  );
  const geometryDirty = roiDirty || tripDirty;
  const dirtyCount = entityDirtyCount + (geometryDirty ? 1 : 0);
  const dirty = dirtyCount > 0;

  const onSaveAll = async () => {
    if (saving || !dirty || !authToken || !sceneId) {
      return;
    }
    setSaving(true);
    try {
      const result = await saveAllDirtyEntities({
        authToken,
        sceneId,
        cameras,
        sensors,
        geometryDirty,
      });
      if (result.saved > 0 && !result.errors.length) {
        toast.show(
          result.saved === 1
            ? "Saved 1 change"
            : `Saved ${result.saved} changes`,
          "ok",
        );
      } else if (result.saved > 0 && result.errors.length) {
        toast.show(
          `Saved ${result.saved}; ${result.errors.length} failed`,
          "bad",
        );
      } else if (result.errors.length) {
        toast.show(result.errors[0] || "Save failed", "bad");
      }
      setRoiDirty(false);
      setTripDirty(false);
    } finally {
      setSaving(false);
    }
  };

  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => {
      const t = ev.target as HTMLElement | null;
      if (
        t &&
        (t.tagName === "INPUT" ||
          t.tagName === "TEXTAREA" ||
          t.isContentEditable)
      ) {
        return;
      }
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "s") {
        ev.preventDefault();
        void onSaveAll();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dirty, saving, authToken, sceneId, cameras, sensors, geometryDirty]);

  const pickTool = (id: ToolId) => {
    if (id === "scale" && !scaleEnabled) {
      return;
    }
    if (id === "select" && !selectEnabled) {
      return;
    }
    setTool(id);
  };

  return (
    <div
      className="ss-viewport-tools is-vertical"
      role="toolbar"
      aria-label="Edit tools"
      aria-orientation="vertical"
    >
      <div className="ss-tools-group" role="group" aria-label="Tools">
        {TOOLS.map((t) => {
          if (t.group === "analytics") {
            return t.id === ANALYTICS_TOOLS[0].id ? (
              <AnalyticsMenu
                key="analytics"
                activeTool={activeTool}
                onPick={pickTool}
                sceneId={sceneId}
                authToken={authToken}
                osmRoiDisabledReason={osmRoiDisabledReason}
              />
            ) : null;
          }
          const disabled =
            (t.id === "scale" && !scaleEnabled) ||
            (t.id === "select" && !selectEnabled);
          let tip = `${t.label} (${t.shortcut})`;
          if (t.id === "scale" && !scaleEnabled) {
            tip = "Scale applies to regions and tripwires";
          } else if (t.id === "select" && !selectEnabled) {
            tip = "Scene map is still loading";
          }
          return (
            <button
              key={t.id}
              type="button"
              className={`ss-tool-btn${activeTool === t.id ? " on" : ""}`}
              onClick={() => pickTool(t.id)}
              aria-disabled={disabled}
              aria-label={t.label}
              data-tip={tip}
              aria-pressed={activeTool === t.id}
            >
              <i className={`bi ${t.icon}`} aria-hidden="true" />
            </button>
          );
        })}
      </div>
      {/* ui-variant: auto */}
      {autoVariant === "generate" ? (
        <>
          <span className="ss-viewport-bar-sep" aria-hidden="true" />
          <GenerateMenu
            sceneId={sceneId}
            authToken={authToken}
            osmRoiDisabledReason={osmRoiDisabledReason}
          />
        </>
      ) : null}
      <span className="ss-viewport-bar-sep" aria-hidden="true" />
      <div className="ss-tools-group" role="group" aria-label="History">
        <button
          type="button"
          className="ss-tool-btn"
          disabled={!canUndo}
          onClick={undo}
          data-tip="Undo (Ctrl+Z)"
          aria-label="Undo"
        >
          <i className="bi bi-arrow-counterclockwise" aria-hidden="true" />
        </button>
        <button
          type="button"
          className="ss-tool-btn"
          disabled={!canRedo}
          onClick={redo}
          data-tip="Redo (Ctrl+Shift+Z)"
          aria-label="Redo"
        >
          <i className="bi bi-arrow-clockwise" aria-hidden="true" />
        </button>
      </div>
      <span className="ss-viewport-bar-sep" aria-hidden="true" />
      <button
        type="button"
        className={`ss-tool-btn ss-tool-save${dirty ? " is-dirty" : ""}`}
        aria-disabled={!dirty || saving || !authToken}
        onClick={() => void onSaveAll()}
        aria-label={saving ? "Saving" : "Save all"}
        data-tip={
          saving
            ? "Saving?"
            : dirty
              ? `Save all (${entityDirtyCount}${geometryDirty ? " + geometry" : ""})`
              : "Save all"
        }
      >
        <i
          className={`bi ${saving ? "bi-arrow-repeat" : "bi-save"}`}
          aria-hidden="true"
        />
      </button>
    </div>
  );
}

export function SceneViewport({
  sceneId = null,
  sceneName = "",
  mapUrl = null,
  mapScale = null,
  assetMarkColors,
  cameras = [],
  sensors = [],
  children = [],
  authToken,
  onOpenLibrary,
  onOpenScene,
  onOpenCameras,
  onOpenSensors,
  onOpenPipelines,
  mode = "live",
  onModeChange,
  mqttConnected = null,
  sceneChrome = null,
  showTopChrome = true,
  isSuperuser = false,
  osmRoiDisabledReason = null,
}: SceneViewportProps) {
  const hostRef = useRef<HTMLDivElement>(null);
  const labelLayerRef = useRef<HTMLDivElement>(null);
  const statsHostRef = useRef<HTMLDivElement>(null);
  const [world, setWorld] = useState<ViewportWorld | null>(null);
  const [webglFailed, setWebglFailed] = useState(false);
  const theme = useTheme();
  const emptyScene = !sceneId;

  useViewportMarks({ assetMarkColors });

  useEffect(() => {
    const host = hostRef.current;
    const labelLayer = labelLayerRef.current;
    if (!host || !labelLayer) {
      return;
    }
    const w = createViewportWorld(host, labelLayer);
    if (!w) {
      setWebglFailed(true);
      return;
    }
    setWorld(w);
    const detachMarks = attachMarkRenderer(w, {
      // Token is stable for a scene session; world rebuilds on sceneId change.
      authToken: sceneId ? authToken : "",
    });
    return () => {
      detachMarks();
      setWorld(null);
      w.dispose();
    };
    // authToken is read at scene open; remounting the WebGL world on token
    // churn would flash the viewport.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sceneId]);

  // three.js Stats (FPS) ? bottom-left, same placement as the legacy 3D UI.
  useEffect(() => {
    if (!world || !statsHostRef.current) {
      return;
    }
    const stats = new Stats();
    stats.showPanel(0);
    statsHostRef.current.replaceChildren(stats.dom);
    const onFrame = () => stats.update();
    world.onFrame.add(onFrame);
    return () => {
      world.onFrame.delete(onFrame);
      statsHostRef.current?.replaceChildren();
    };
  }, [world]);

  useEffect(() => {
    world?.setTheme(theme);
  }, [world, theme]);

  useSceneMap(world, {
    sceneId: sceneId || "",
    sceneName,
    mapUrl,
    mapScale,
    authToken,
  });
  useGlbLayers(sceneId || "", emptyScene ? "" : authToken);
  useMapSeeThrough(world);
  useViewportEntities(world, {
    cameras: emptyScene ? [] : cameras,
    sensors: emptyScene ? [] : sensors,
    children: emptyScene ? [] : children,
    authToken: emptyScene ? "" : authToken,
  });
  // Before useViewportTools: its capture listeners must see a press on a region point first.
  useRegionVertexEdit(world);
  useViewportTools(world);
  useCalibrateSession(world, emptyScene ? "" : authToken, mapScale);
  useLiveCameraProjection(world, emptyScene ? [] : cameras);
  usePointCloudLayer(world, emptyScene ? [] : cameras);

  const calibrating = useCalibrateStore((s) => s.active) && !emptyScene;
  const visualizing = useVisualizeStore((s) => s.active) && !emptyScene;
  const splitActive = calibrating || visualizing;
  const mapStatus = useViewportStore((s) => s.mapStatus);
  const reloadSceneMap = useViewportStore((s) => s.reloadSceneMap);

  // View state -> world (presets, projection, grid).
  useEffect(() => {
    if (!world) {
      return;
    }
    return useViewportStore.subscribe((s, prev) => {
      if (s.viewPreset !== prev.viewPreset || s.ortho !== prev.ortho) {
        world.setActiveCamera(s.ortho);
      }
      if (s.showGrid !== prev.showGrid) {
        world.setGridVisible(s.showGrid);
      }
    });
  }, [world]);

  // Keyboard: 5 toggles persp/ortho (tool keys live in useViewportTools).
  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => {
      const t = ev.target as HTMLElement | null;
      if (
        t &&
        (t.tagName === "INPUT" ||
          t.tagName === "TEXTAREA" ||
          t.isContentEditable)
      ) {
        return;
      }
      const s = getViewportState();
      if (ev.key === "5") {
        s.setOrtho(!s.ortho);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  return (
    <div
      className={[
        "ss-viewport",
        calibrating ? "is-calibrating" : "",
        splitActive ? "is-split" : "",
        emptyScene ? "is-empty" : "",
      ]
        .filter(Boolean)
        .join(" ")}
      data-scene-id={sceneId || ""}
    >
      {showTopChrome ? (
        <>
          <ViewportMenuBar
            onOpenScene={onOpenScene}
            onOpenCameras={onOpenCameras}
            onOpenSensors={onOpenSensors}
            onOpenPipelines={onOpenPipelines}
            onOpenLibrary={onOpenLibrary}
            mqttConnected={mqttConnected}
          />
          <ViewportOptionsBar
            emptyScene={emptyScene}
            calibrating={splitActive}
            mode={mode}
            onModeChange={onModeChange}
            sceneChrome={emptyScene ? null : sceneChrome}
          />
        </>
      ) : null}
      {!emptyScene && calibrating ? (
        <CalibrateWizard
          sceneId={sceneId || ""}
          authToken={authToken}
          cameras={cameras}
        />
      ) : null}
      {!emptyScene && visualizing && !calibrating ? (
        <VisualizeBar cameras={cameras} isSuperuser={isSuperuser} />
      ) : null}
      <div className="ss-viewport-stage">
        {!emptyScene && !splitActive ? (
          <ToolHeader
            sceneId={sceneId || ""}
            authToken={authToken}
            cameras={cameras}
            sensors={sensors}
            osmRoiDisabledReason={osmRoiDisabledReason}
          />
        ) : null}
        <div className={splitActive ? "ss-viewport-split" : "ss-viewport-main"}>
          <div
            className={[
              splitActive ? "ss-viewport-split-3d" : "ss-viewport-main-3d",
              mapStatus === "loading" ? "is-map-loading" : "",
            ]
              .filter(Boolean)
              .join(" ")}
          >
            <div className="ss-viewport-host" ref={hostRef}>
              {webglFailed && (
                <p className="ss-viewport-error">
                  WebGL is not available in this browser.
                </p>
              )}
            </div>
            <div
              className="ss-viewport-labels"
              ref={labelLayerRef}
              aria-hidden="true"
            />
            <div
              className="ss-viewport-stats"
              ref={statsHostRef}
              aria-hidden="true"
            />
            <ViewportPoweredBy />
            <VariantsPanel />
            {mapStatus === "loading" ? (
              <LoadingOverlay label="Loading scene map…" />
            ) : null}
            {mapStatus === "error" ? (
              <div className="ss-map-error" role="alert">
                <span>Couldn&apos;t load the scene map.</span>
                <Button variant="secondary" onClick={reloadSceneMap}>
                  Retry
                </Button>
              </div>
            ) : null}
            {sceneId ? (
              <AreaSelectBar
                sceneId={sceneId}
                authToken={authToken}
                osmRoiDisabledReason={osmRoiDisabledReason}
              />
            ) : null}
            {sceneId ? <RegionMergeBar /> : null}
          </div>
          {calibrating ? <CalibrateFeedPane cameras={cameras} /> : null}
          {visualizing && !calibrating ? <VisualizeFeedPane /> : null}
        </div>
      </div>
    </div>
  );
}
