// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/**
 * SPA shell entry: chrome + page islands from ui-bootstrap API.
 * Mounted by /static/ui/shell.html and Django sscape/spa_shell.html.
 */
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { loadUiBootstrap } from "./lib/uiBootstrap";
import { ensureSceneDetailDom } from "./lib/ensureSceneDetailDom";
import { ensureGeospatialApiKeyScripts } from "./lib/geospatialApiKeys";
import { ensureSceneLegacyScripts } from "./lib/ensureSceneLegacy";
import { AppChrome } from "./chrome/AppChrome";
import type { ChromeBootstrap } from "./chrome/types";
import {
  ScenesHomeApp,
  type ScenesHomeBootstrap,
} from "./scenes/ScenesHomeApp";
import { SceneDetailApp } from "./scene/SceneDetailApp";
import type { SceneDetailBootstrap } from "./scene/types";
import { AdminListApp, type AdminListBootstrap } from "./admin/AdminListApp";
import { ToastProvider } from "./components/ToastProvider";
import { ModelsDirectoryApp } from "./models/ModelsDirectoryApp";
import { PipelinesApp } from "./pipelines/PipelinesApp";
import "./tokens/tokens.css";
import "./scene-detail.css";

function sceneIdFromPath(): string | null {
  const m = window.location.pathname.match(
    /^\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\/?/i,
  );
  return m?.[1] ?? null;
}

function listKindFromPath():
  "cameras" | "sensors" | "assets" | "models" | "pipelines" | null {
  const path = window.location.pathname;
  if (path.includes("/cam/list") || path.startsWith("/cameras")) {
    return "cameras";
  }
  if (path.includes("/singleton_sensor/list") || path.startsWith("/sensors")) {
    return "sensors";
  }
  if (path.includes("/asset/list") || path.startsWith("/assets")) {
    return "assets";
  }
  if (path.includes("/model/list") || path.startsWith("/models")) {
    return "models";
  }
  if (path.includes("/pipelines")) {
    return "pipelines";
  }
  return null;
}

async function mountChrome(showNav: boolean): Promise<void> {
  const bootstrap = await loadUiBootstrap<ChromeBootstrap>(
    "ss-chrome-bootstrap",
    "chrome",
  );
  const host = document.getElementById("ss-chrome-root");
  if (!bootstrap || !host) {
    return;
  }
  createRoot(host).render(
    <StrictMode>
      <AppChrome bootstrap={bootstrap} showNav={showNav} />
    </StrictMode>,
  );
}

async function mountAdminList(
  spaRoot: HTMLElement,
  page: "cameras" | "sensors" | "assets",
): Promise<void> {
  const bootstrap = await loadUiBootstrap<AdminListBootstrap>(
    "ss-admin-list-bootstrap",
    page,
  );
  if (!bootstrap) {
    return;
  }
  const listRoot = document.createElement("div");
  listRoot.id = "ss-admin-list-root";
  spaRoot.appendChild(listRoot);
  createRoot(listRoot).render(
    <StrictMode>
      <AdminListApp bootstrap={bootstrap} />
    </StrictMode>,
  );
  // Sheets island is a separate entry; dynamic import runs its mount.
  await import("./list-sheets-main");
}

async function mountModels(spaRoot: HTMLElement): Promise<void> {
  const bootstrap = await loadUiBootstrap<{ isSuperuser?: boolean }>(
    "ss-models-directory-bootstrap",
    "models",
  );
  if (!bootstrap) {
    return;
  }
  const root = document.createElement("div");
  root.id = "ss-models-directory-root";
  spaRoot.appendChild(root);
  createRoot(root).render(
    <StrictMode>
      <ToastProvider>
        <ModelsDirectoryApp isSuperuser={Boolean(bootstrap.isSuperuser)} />
      </ToastProvider>
    </StrictMode>,
  );
}

async function mountPipelines(spaRoot: HTMLElement): Promise<void> {
  const bootstrap = await loadUiBootstrap<{
    authToken: string;
    isSuperuser?: boolean;
  }>("ss-pipelines-bootstrap", "pipelines");
  if (!bootstrap) {
    return;
  }
  const root = document.createElement("div");
  root.id = "ss-pipelines-root";
  spaRoot.appendChild(root);
  createRoot(root).render(
    <StrictMode>
      <ToastProvider>
        <PipelinesApp
          authToken={bootstrap.authToken}
          isSuperuser={Boolean(bootstrap.isSuperuser)}
        />
      </ToastProvider>
    </StrictMode>,
  );
}

async function mountPage(): Promise<void> {
  const spaRoot = document.getElementById("ss-spa-root");
  if (!spaRoot) {
    return;
  }
  const sceneId = sceneIdFromPath();
  if (sceneId) {
    const bootstrap = await loadUiBootstrap<SceneDetailBootstrap>(
      "ss-scene-detail-bootstrap",
      "scene",
      sceneId,
    );
    if (!bootstrap) {
      return;
    }
    // Single-pane owns the scene workspace: never load Snap/sscape.js.
    await ensureSceneLegacyScripts({ reactMap: true });
    ensureGeospatialApiKeyScripts(bootstrap);
    const detailRoot = document.createElement("div");
    detailRoot.id = "ss-scene-detail-root";
    detailRoot.className = "ss-scene-detail-root";
    spaRoot.appendChild(detailRoot);
    window.ssUseReactMap = true;
    window.ssReactOwnsMqtt = true;
    window.ssReactOwnsCameraStrip = true;
    ensureSceneDetailDom(bootstrap);
    window.ssRefreshSceneId?.();
    document.documentElement.classList.add("ss-scene-workspace");
    document.body.classList.add("ss-scene-workspace");
    createRoot(detailRoot).render(
      <StrictMode>
        <SceneDetailApp bootstrap={bootstrap} />
      </StrictMode>,
    );
    return;
  }

  const listKind = listKindFromPath();
  if (listKind === "models") {
    await mountModels(spaRoot);
    return;
  }
  if (listKind === "pipelines") {
    await mountPipelines(spaRoot);
    return;
  }
  if (listKind) {
    await mountAdminList(spaRoot, listKind);
    return;
  }

  const bootstrap = await loadUiBootstrap<ScenesHomeBootstrap>(
    "ss-scenes-home-bootstrap",
    "scenes",
  );
  if (!bootstrap) {
    return;
  }
  ensureGeospatialApiKeyScripts(bootstrap);
  const homeRoot = document.createElement("div");
  homeRoot.id = "ss-scenes-home-app";
  spaRoot.appendChild(homeRoot);
  createRoot(homeRoot).render(
    <StrictMode>
      <ScenesHomeApp bootstrap={bootstrap} />
    </StrictMode>,
  );
}

async function main(): Promise<void> {
  // Scene home + scene detail use ViewportMenuBar; skip the legacy top navbar
  // so hard-contract nav ids are not duplicated. Browse lists keep AppChrome.
  const workspaceChrome = !listKindFromPath();
  if (workspaceChrome) {
    document.documentElement.classList.add("ss-workspace-chrome");
    document.body.classList.add("ss-workspace-chrome");
  }
  await mountChrome(!workspaceChrome);
  await mountPage();
}

void main();
