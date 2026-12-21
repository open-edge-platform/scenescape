// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useCallback, useEffect, useState } from "react";
import { useSceneMqtt, useCameraStripMqtt } from "../mqtt";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { ToastProvider } from "../components/ToastProvider";
import { LegacyConfirmHost } from "../components/LegacyConfirmHost";
import { SinglePaneView } from "../panels/SinglePaneView";
import { GeometryBootstrap } from "./GeometryBootstrap";
import { SceneWorkspaceSheets } from "../sheets/SceneWorkspaceSheets";
import { SceneQrModal } from "./SceneQrModal";
import { SceneMapSetupHelper } from "./SceneMapSetupHelper";
import { bindSceneExport } from "../lib/exportScene";
import { deleteViaRest } from "../lib/restDelete";
import { persistSceneGeometry } from "../lib/roiPersist";
import { setTripwireHiddenPredicate } from "../lib/entityPersist";
import { getViewportState } from "../viewport/store";
import { useMqttConnected, useCameraRates } from "./useLiveChrome";
import type { SceneDetailBootstrap } from "./types";
import "./SceneDetailPage.css";

const isTripwireHidden = (uuid: string) =>
  getViewportState().entities[uuid]?.visible === false;

type Props = {
  bootstrap: SceneDetailBootstrap;
};

function SceneDetailInner({ bootstrap }: Props) {
  const { scene, urls, isSuperuser } = bootstrap;
  const [sceneDeleteOpen, setSceneDeleteOpen] = useState(false);
  const [sceneDeleteBusy, setSceneDeleteBusy] = useState(false);
  const [sceneDeleteError, setSceneDeleteError] = useState<string | null>(null);
  const mqttConnected = useMqttConnected();
  const cameraRates = useCameraRates();
  const [cameras, setCameras] = useState(bootstrap.cameras);
  const [sensors, setSensors] = useState(bootstrap.sensors || []);
  const [children, setChildren] = useState(bootstrap.children || []);
  const [sceneRate, setSceneRate] = useState("--");
  const [directoryRefresh, setDirectoryRefresh] = useState(0);
  const onDirectoryChanged = useCallback((_kind: "cameras" | "sensors") => {
    setDirectoryRefresh((n) => n + 1);
  }, []);

  useSceneMqtt({
    sceneId: scene.id,
    wssConnection: scene.wssConnection || "",
    enabled: true,
  });
  useCameraStripMqtt(true);

  // The 3D viewport saves through window.ssPersistGeometry (frozen bridge).
  useEffect(() => {
    const authToken = bootstrap.authToken || "";
    const sid = scene.id;
    const persist = (
      options?: { preferHidden?: boolean; onlyRegionId?: string } | string[],
    ) =>
      persistSceneGeometry(
        authToken,
        sid,
        Array.isArray(options) ? undefined : options,
        isTripwireHidden,
      );
    window.ssPersistGeometry = persist;
    return () => {
      if (window.ssPersistGeometry === persist) {
        delete window.ssPersistGeometry;
      }
    };
  }, [bootstrap.authToken, scene.id]);

  useEffect(() => {
    setTripwireHiddenPredicate(isTripwireHidden);
    return () => setTripwireHiddenPredicate(() => false);
  }, []);

  useEffect(() => bindSceneExport(scene.id), [scene.id]);

  useEffect(() => {
    const setSceneRateCb = (hz: string) => setSceneRate(hz || "--");
    window.ssSceneTelemetry = {
      ...(window.ssSceneTelemetry || {}),
      setSceneRate: setSceneRateCb,
    };
    const onSceneRate = (ev: Event) => {
      const detail = (ev as CustomEvent<{ hz: string }>).detail;
      if (detail?.hz !== undefined) {
        setSceneRateCb(detail.hz);
      }
    };
    const onClear = () => setSceneRate("--");
    window.addEventListener("ss-scene-rate", onSceneRate);
    window.addEventListener("ss-telemetry-clear", onClear);
    return () => {
      window.removeEventListener("ss-scene-rate", onSceneRate);
      window.removeEventListener("ss-telemetry-clear", onClear);
    };
  }, []);

  const confirmSceneDelete = useCallback(async () => {
    if (!urls.sceneDelete) {
      return;
    }
    setSceneDeleteBusy(true);
    setSceneDeleteError(null);
    try {
      await deleteViaRest(
        urls.sceneDelete,
        bootstrap.authToken || "",
        urls.scenesHome || "/",
      );
    } catch (e) {
      setSceneDeleteBusy(false);
      setSceneDeleteError(e instanceof Error ? e.message : "Delete failed");
    }
  }, [bootstrap.authToken, urls.sceneDelete, urls.scenesHome]);

  const deleteImpact = bootstrap.deleteImpact;
  const setupReconstruct =
    typeof window !== "undefined" &&
    new URLSearchParams(window.location.search).get("setup") === "reconstruct";
  const showMapSetup = isSuperuser && !scene.mapUrl;

  return (
    <div className="ss-scene-detail ss-scene-detail--single-pane">
      <div className="ss-workspace-body ss-workspace-body--single">
        <SinglePaneView
          sceneId={scene.id}
          sceneName={scene.name}
          mapUrl={scene.mapUrl}
          mapScale={scene.scale}
          osmRoiDisabledReason={scene.osmRoiDisabledReason}
          assetMarkColors={bootstrap.assetMarkColors}
          cameras={cameras}
          sensors={sensors}
          children={children}
          onCamerasChange={setCameras}
          onSensorsChange={setSensors}
          onChildrenChange={setChildren}
          cameraRates={cameraRates}
          authToken={bootstrap.authToken}
          isSuperuser={isSuperuser}
          mqttConnected={mqttConnected}
          wssConnection={scene.wssConnection || ""}
          sceneChrome={{
            sceneName: scene.name,
            isSuperuser,
            canDelete: Boolean(urls.sceneDelete),
            showQr: Boolean(scene.pairing),
            sceneRate,
            onDeleteScene: () => {
              setSceneDeleteError(null);
              setSceneDeleteOpen(true);
            },
          }}
          directoryRefreshToken={directoryRefresh}
          setupHelper={
            showMapSetup ? (
              <SceneMapSetupHelper
                sceneId={scene.id}
                authToken={bootstrap.authToken}
                cameraCount={cameras.length}
                setupReconstruct={setupReconstruct}
                onMeshComplete={() => {
                  window.location.href = window.location.pathname;
                }}
              />
            ) : null
          }
        />
      </div>
      {isSuperuser && scene.pairing ? (
        <SceneQrModal uri={scene.pairing.uri} svg={scene.pairing.svg} />
      ) : null}
      <GeometryBootstrap
        sceneId={scene.id}
        initialRegions={bootstrap.regions || []}
        initialTripwires={bootstrap.tripwires || []}
      />
      <SceneWorkspaceSheets
        sceneId={scene.id}
        authToken={bootstrap.authToken}
        isSuperuser={isSuperuser}
        isKubernetes={Boolean(bootstrap.isKubernetes)}
        scenes={bootstrap.scenes || []}
        cameras={cameras}
        sensors={sensors}
        onCamerasChange={setCameras}
        onSensorsChange={setSensors}
        onChildrenChange={setChildren}
        mapUrl={scene.mapUrl}
        mapScale={scene.scale}
        onDirectoryChanged={onDirectoryChanged}
      />
      <ConfirmDialog
        open={sceneDeleteOpen}
        title="Delete scene?"
        confirmLabel="Delete scene"
        danger
        busy={sceneDeleteBusy}
        onConfirm={confirmSceneDelete}
        onCancel={() => {
          if (!sceneDeleteBusy) {
            setSceneDeleteOpen(false);
          }
        }}
      >
        <p>
          Are you sure you want to delete <strong>{scene.name}</strong>?
        </p>
        <p>If you proceed, the following cannot be undone:</p>
        <ul>
          <li>The scene will be permanently deleted</li>
          {(deleteImpact?.sensors ?? 0) > 0 ? (
            <li>
              {deleteImpact?.sensors} camera(s) and/or sensor(s) will be
              orphaned
            </li>
          ) : null}
          {(deleteImpact?.regions ?? 0) > 0 ? (
            <li>{deleteImpact?.regions} region(s) will be deleted</li>
          ) : null}
          {(deleteImpact?.tripwires ?? 0) > 0 ? (
            <li>{deleteImpact?.tripwires} tripwire(s) will be deleted</li>
          ) : null}
        </ul>
        {sceneDeleteError ? (
          <p className="ss-confirm-error">{sceneDeleteError}</p>
        ) : null}
      </ConfirmDialog>
    </div>
  );
}

export function SceneDetailPage({ bootstrap }: Props) {
  return (
    <ToastProvider>
      <LegacyConfirmHost>
        <SceneDetailInner bootstrap={bootstrap} />
      </LegacyConfirmHost>
    </ToastProvider>
  );
}
