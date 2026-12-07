// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { loadUiBootstrap } from "./lib/uiBootstrap";
import { ensureSceneDetailDom } from "./lib/ensureSceneDetailDom";
import { ensureGeospatialApiKeyScripts } from "./lib/geospatialApiKeys";
import { ensureSceneLegacyScripts } from "./lib/ensureSceneLegacy";
import { SceneDetailApp } from "./scene/SceneDetailApp";
import type { SceneDetailBootstrap } from "./scene/types";
import "./tokens/tokens.css";
import "./scene-detail.css";

function sceneIdFromPath(): string | undefined {
  const m = window.location.pathname.match(
    /^\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\/?/i,
  );
  return m?.[1];
}

async function main(): Promise<void> {
  const bootstrap = await loadUiBootstrap<SceneDetailBootstrap>(
    "ss-scene-detail-bootstrap",
    "scene",
    sceneIdFromPath(),
  );
  const rootEl = document.getElementById("ss-scene-detail-root");
  if (!bootstrap || !rootEl) {
    return;
  }
  // Single-pane owns the scene workspace: never load Snap/sscape.js.
  await ensureSceneLegacyScripts({ reactMap: true });
  ensureGeospatialApiKeyScripts(bootstrap);
  window.ssUseReactMap = true;
  window.ssReactOwnsMqtt = true;
  window.ssReactOwnsCameraStrip = true;
  ensureSceneDetailDom(bootstrap);
  document.documentElement.classList.add("ss-scene-workspace");
  document.body.classList.add("ss-scene-workspace");
  createRoot(rootEl).render(
    <StrictMode>
      <SceneDetailApp bootstrap={bootstrap} />
    </StrictMode>,
  );
}

void main();
