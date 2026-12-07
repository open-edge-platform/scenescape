// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/**
 * Legacy Mapbox/Google plugins read keys from Django-style json_script nodes.
 * SPA / static shells get keys from ui-bootstrap; mirror them into the DOM.
 */
function ensureJsonScript(id: string, value: string): void {
  let el = document.getElementById(id) as HTMLScriptElement | null;
  if (!el) {
    el = document.createElement("script");
    el.id = id;
    el.type = "application/json";
    document.body.appendChild(el);
  }
  el.textContent = JSON.stringify(value ?? "");
}

export function ensureGeospatialApiKeyScripts(keys: {
  googleMapsApiKey?: string;
  mapboxApiKey?: string;
}): void {
  ensureJsonScript("google-maps-api-key", keys.googleMapsApiKey ?? "");
  ensureJsonScript("mapbox-api-key", keys.mapboxApiKey ?? "");
}
