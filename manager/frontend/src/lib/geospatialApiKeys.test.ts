// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ensureGeospatialApiKeyScripts } from "./geospatialApiKeys";

type FakeScript = {
  id: string;
  type: string;
  textContent: string;
};

function installFakeDocument(): { scripts: Map<string, FakeScript> } {
  const scripts = new Map<string, FakeScript>();
  const body = {
    appendChild(el: FakeScript) {
      scripts.set(el.id, el);
      return el;
    },
  };
  vi.stubGlobal("document", {
    body,
    getElementById(id: string) {
      return scripts.get(id) ?? null;
    },
    createElement(tag: string) {
      if (tag !== "script") {
        throw new Error(`unexpected element: ${tag}`);
      }
      return { id: "", type: "", textContent: "" } as FakeScript;
    },
  });
  return { scripts };
}

describe("ensureGeospatialApiKeyScripts", () => {
  beforeEach(() => {
    installFakeDocument();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("mirrors bootstrap keys into json_script nodes for legacy plugins", () => {
    ensureGeospatialApiKeyScripts({
      googleMapsApiKey: "gmaps-test",
      mapboxApiKey: "mapbox-test",
    });

    const gmaps = document.getElementById(
      "google-maps-api-key",
    ) as HTMLScriptElement | null;
    const mapbox = document.getElementById(
      "mapbox-api-key",
    ) as HTMLScriptElement | null;
    expect(gmaps?.type).toBe("application/json");
    expect(mapbox?.type).toBe("application/json");
    expect(JSON.parse(gmaps?.textContent || "")).toBe("gmaps-test");
    expect(JSON.parse(mapbox?.textContent || "")).toBe("mapbox-test");
  });

  it("updates existing script nodes when keys change", () => {
    ensureGeospatialApiKeyScripts({
      googleMapsApiKey: "old",
      mapboxApiKey: "old",
    });
    ensureGeospatialApiKeyScripts({
      googleMapsApiKey: "new-gmaps",
      mapboxApiKey: "new-mapbox",
    });

    expect(
      JSON.parse(
        document.getElementById("google-maps-api-key")?.textContent || "",
      ),
    ).toBe("new-gmaps");
    expect(
      JSON.parse(document.getElementById("mapbox-api-key")?.textContent || ""),
    ).toBe("new-mapbox");
  });

  it("writes empty strings when keys are omitted", () => {
    ensureGeospatialApiKeyScripts({});
    expect(
      JSON.parse(
        document.getElementById("google-maps-api-key")?.textContent || "x",
      ),
    ).toBe("");
    expect(
      JSON.parse(document.getElementById("mapbox-api-key")?.textContent || "x"),
    ).toBe("");
  });
});
