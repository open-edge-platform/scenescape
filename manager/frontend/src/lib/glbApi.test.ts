// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { glbApi } from "./glbApi";

vi.mock("./session", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./session")>()),
  getCsrfToken: () => "csrf-token",
}));

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("glbApi", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    fetchMock = vi.fn(async () => jsonResponse({ ok: true }));
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  function lastCall(): [string, RequestInit] {
    return fetchMock.mock.calls[fetchMock.mock.calls.length - 1] as [
      string,
      RequestInit,
    ];
  }

  it("lists the layers of a scene with the Token header", async () => {
    await glbApi.listLayers("tok", "scene 1");
    const [url, init] = lastCall();
    expect(url).toBe("/api/v1/scene/scene%201/geospatial-glbs");
    expect(init.method).toBe("GET");
    expect((init.headers as Record<string, string>).Authorization).toBe(
      "Token tok",
    );
  });

  it("stages a GLB as multipart form data", async () => {
    const file = new File(["glb"], "model.glb");
    await glbApi.stagePreview("tok", "s1", file);
    const [url, init] = lastCall();
    expect(url).toBe("/api/v1/scene/s1/geospatial-glb-preview");
    expect(init.method).toBe("POST");
    expect((init.headers as Record<string, string>)["X-CSRFToken"]).toBe(
      "csrf-token",
    );
    expect((init.body as FormData).get("file")).toBeInstanceOf(File);
  });

  it("creates a layer from a staged token and replaces by layer_id", async () => {
    const anchor = { lat: 1, lng: 2, heading_deg: 90 };
    await glbApi.createLayer("tok", "s1", {
      token: "t1",
      anchor,
      enabled: true,
    });
    let [url, init] = lastCall();
    expect(url).toBe("/api/v1/scene/s1/geospatial-glbs");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({
      token: "t1",
      anchor,
      enabled: true,
    });

    await glbApi.createLayer("tok", "s1", {
      token: "t2",
      anchor,
      enabled: false,
      layer_id: "L1",
    });
    [url, init] = lastCall();
    expect(JSON.parse(init.body as string).layer_id).toBe("L1");
  });

  it("updates and removes one layer by id", async () => {
    await glbApi.updateLayer("tok", "s1", "L1", { enabled: true });
    let [url, init] = lastCall();
    expect(url).toBe("/api/v1/scene/s1/geospatial-glbs/L1");
    expect(init.method).toBe("PUT");
    expect(JSON.parse(init.body as string)).toEqual({ enabled: true });

    await glbApi.removeLayer("tok", "s1", "L1");
    [url, init] = lastCall();
    expect(url).toBe("/api/v1/scene/s1/geospatial-glbs/L1");
    expect(init.method).toBe("DELETE");
  });

  it("sets the apply-all switch with a boolean body", async () => {
    await glbApi.applyAll("tok", "s1", true);
    const [url, init] = lastCall();
    expect(url).toBe("/api/v1/scene/s1/geospatial-glbs/apply-all");
    expect(init.method).toBe("PUT");
    expect(JSON.parse(init.body as string)).toEqual({ apply: true });
  });

  it("rejects with the server error message", async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse(
        { error: "Anchor must be within 50 km of the map center" },
        400,
      ),
    );
    await expect(
      glbApi.createLayer("tok", "s1", {
        token: "t1",
        anchor: { lat: 0, lng: 0, heading_deg: 0 },
        enabled: false,
      }),
    ).rejects.toMatchObject({
      status: 400,
      message: "Anchor must be within 50 km of the map center",
    });
  });
});
