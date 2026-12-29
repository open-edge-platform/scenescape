// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { tokenAuthHeaders } from "./session";

const API_BASE = "/api/v1";

/** The scene has an applied GLB map that a generated mesh would replace. */
export class GlbAppliedError extends Error {}

export async function startMeshGeneration(
  authToken: string,
  sceneId: string,
  overrideGlb = false,
): Promise<string> {
  const body = new FormData();
  if (overrideGlb) body.append("override_glb", "true");
  const resp = await fetch(
    `${API_BASE}/scene/${encodeURIComponent(sceneId)}/generate-mesh/`,
    {
      method: "POST",
      credentials: "same-origin",
      headers: {
        Accept: "application/json",
        ...tokenAuthHeaders(authToken),
      },
      body,
    },
  );
  const data = (await resp.json().catch(() => ({}))) as {
    success?: boolean;
    request_id?: string;
    error?: string;
    glb_applied?: boolean;
  };
  if (resp.status === 409 && data.glb_applied) {
    throw new GlbAppliedError(
      data.error || "A GLB map is applied to this scene.",
    );
  }
  if (!resp.ok || data.success === false) {
    throw new Error(data.error || `Generate mesh failed (HTTP ${resp.status})`);
  }
  if (!data.request_id) {
    throw new Error("Generate mesh response missing request_id");
  }
  return data.request_id;
}

export type MeshStatusResult = {
  unanchored_cameras?: string[];
};

export async function pollMeshStatus(
  authToken: string,
  sceneId: string,
  requestId: string,
  opts?: { timeoutMs?: number; intervalMs?: number },
): Promise<MeshStatusResult> {
  const timeout = opts?.timeoutMs ?? 15 * 60 * 1000;
  const interval = opts?.intervalMs ?? 1500;
  const start = Date.now();
  while (true) {
    if (Date.now() - start > timeout) {
      throw new Error("Timed out waiting for mesh generation.");
    }
    const resp = await fetch(
      `${API_BASE}/scene/${encodeURIComponent(sceneId)}/generate-mesh-status/?request_id=${encodeURIComponent(requestId)}`,
      {
        credentials: "same-origin",
        headers: {
          Accept: "application/json",
          ...tokenAuthHeaders(authToken),
        },
      },
    );
    const data = (await resp.json().catch(() => ({}))) as {
      success?: boolean;
      state?: string;
      error?: string;
      unanchored_cameras?: string[];
    };
    if (!resp.ok) {
      throw new Error(data.error || "Status check failed");
    }
    if (data.success === false) {
      throw new Error(data.error || "Mesh generation failed");
    }
    if (data.state === "complete") {
      return {
        unanchored_cameras: data.unanchored_cameras,
      };
    }
    if (data.state === "failed") {
      throw new Error(data.error || "Mesh generation failed");
    }
    await new Promise((r) => setTimeout(r, interval));
  }
}

export async function checkMappingServiceAvailable(
  authToken: string,
): Promise<boolean> {
  if (!authToken) {
    return false;
  }
  try {
    const resp = await fetch("/mapping-service/status/", {
      method: "GET",
      credentials: "same-origin",
      headers: {
        Accept: "application/json",
        ...tokenAuthHeaders(authToken),
      },
    });
    if (!resp.ok) {
      return false;
    }
    const status = (await resp.json()) as { available?: boolean };
    return Boolean(status.available);
  } catch {
    return false;
  }
}
