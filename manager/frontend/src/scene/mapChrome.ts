// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/**
 * Map chrome toggles for React scene detail (trails / telemetry / ROI coloring).
 * Replaces sscape.js document.ready handlers when Snap is not loaded.
 */

import { setSceneMqttTelemetryEnabled } from "../mqtt/sceneMqttHandlers";
import {
  reapplyRoiColors,
  seedRoiSectorsFromDom,
  setRoiColoringEnabled,
  isRoiColoringEnabled,
  installRoiOccupancyBridges,
} from "./map/roiOccupancy";

function onTrailsChange(): void {
  const el = document.getElementById("show-trails") as HTMLInputElement | null;
  const show = Boolean(el?.checked);
  window.dispatchEvent(
    new CustomEvent("ss-show-trails", { detail: { show } }),
  );
}

function onTelemetryChange(): void {
  const el = document.getElementById(
    "show-telemetry",
  ) as HTMLInputElement | null;
  const enabled = Boolean(el?.checked);
  setSceneMqttTelemetryEnabled(enabled);
  document
    .querySelectorAll(".ss-scene-rate")
    .forEach((node) => node.classList.toggle("telemetry-hide", !enabled));
  if (!enabled) {
    const sceneRate = document.getElementById("scene-rate");
    if (sceneRate) {
      sceneRate.textContent = "--";
    }
    document.querySelectorAll(".rate").forEach((node) => {
      node.textContent = "--";
      node.classList.add("telemetry-hide");
    });
    window.ssSceneTelemetry?.clearRates?.();
    window.ssSceneTelemetry?.setSceneRate?.("--");
    window.dispatchEvent(new CustomEvent("ss-telemetry-clear"));
    document.querySelectorAll(".mark-tooltip").forEach((node) => {
      node.classList.add("telemetry-hide");
    });
  } else {
    document.querySelectorAll(".mark-tooltip").forEach((node) => {
      node.classList.remove("telemetry-hide");
    });
  }
}

function onColoringChange(): void {
  const el = document.getElementById(
    "coloring-switch",
  ) as HTMLInputElement | null;
  setRoiColoringEnabled(Boolean(el?.checked));
  reapplyRoiColors();
}

/** Bind map chrome once for React-map scene detail. */
export function bindReactMapChrome(): () => void {
  installRoiOccupancyBridges();
  seedRoiSectorsFromDom();

  const trails = document.getElementById(
    "show-trails",
  ) as HTMLInputElement | null;
  const telemetry = document.getElementById(
    "show-telemetry",
  ) as HTMLInputElement | null;
  const coloring = document.getElementById(
    "coloring-switch",
  ) as HTMLInputElement | null;

  if (coloring) {
    coloring.checked = isRoiColoringEnabled();
  }
  setSceneMqttTelemetryEnabled(Boolean(telemetry?.checked));

  trails?.addEventListener("change", onTrailsChange);
  telemetry?.addEventListener("change", onTelemetryChange);
  coloring?.addEventListener("change", onColoringChange);

  // Toggles may mount after first paint (portal into map host).
  const mo = new MutationObserver(() => {
    const c = document.getElementById(
      "coloring-switch",
    ) as HTMLInputElement | null;
    if (c && !c.dataset.ssBound) {
      c.dataset.ssBound = "1";
      c.checked = isRoiColoringEnabled();
      c.addEventListener("change", onColoringChange);
    }
    const t = document.getElementById(
      "show-trails",
    ) as HTMLInputElement | null;
    if (t && !t.dataset.ssBound) {
      t.dataset.ssBound = "1";
      t.addEventListener("change", onTrailsChange);
    }
    const tel = document.getElementById(
      "show-telemetry",
    ) as HTMLInputElement | null;
    if (tel && !tel.dataset.ssBound) {
      tel.dataset.ssBound = "1";
      tel.addEventListener("change", onTelemetryChange);
    }
  });
  mo.observe(document.body, { childList: true, subtree: true });

  return () => {
    mo.disconnect();
    trails?.removeEventListener("change", onTrailsChange);
    telemetry?.removeEventListener("change", onTelemetryChange);
    coloring?.removeEventListener("change", onColoringChange);
  };
}
