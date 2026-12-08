// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { afterEach, describe, expect, it, vi } from "vitest";

import { api } from "./rest";

vi.mock("./session", () => ({
  getCsrfToken: vi.fn(() => "csrf-token"),
  tokenAuthHeaders: (token: string) =>
    token ? { Authorization: `Token ${token}` } : {},
}));

describe("api.saveSceneGeometry", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("sends the CSRF header so session-authenticated saves are not rejected with 403", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ roi_ids: {}, trip_ids: {} }),
    });
    vi.stubGlobal("fetch", fetchMock);

    await api.saveSceneGeometry("tok", "scene-1", { rois: [], tripwires: [] });

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/scene/scene-1/geometry");
    expect(init.method).toBe("POST");
    const headers = init.headers as Record<string, string>;
    expect(headers["X-CSRFToken"]).toBe("csrf-token");
    expect(headers.Authorization).toBe("Token tok");
  });
});
