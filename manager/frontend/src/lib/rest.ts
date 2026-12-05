// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { tokenAuthHeaders } from "./session";

export type RestError = {
  status: number;
  message: string;
  body?: unknown;
};

const API_BASE = "/api/v1";

async function parseError(resp: Response): Promise<RestError> {
  let body: unknown;
  let message = resp.statusText || `HTTP ${resp.status}`;
  try {
    body = await resp.json();
    if (body && typeof body === "object") {
      const obj = body as Record<string, unknown>;
      if (typeof obj.detail === "string") {
        message = obj.detail;
      } else if (
        Array.isArray(obj.non_field_errors) &&
        obj.non_field_errors[0]
      ) {
        message = String(obj.non_field_errors[0]);
      } else {
        const parts: string[] = [];
        for (const [key, val] of Object.entries(obj)) {
          if (Array.isArray(val) && val.length && typeof val[0] === "string") {
            parts.push(`${key}: ${val[0]}`);
          } else if (val && typeof val === "object") {
            // Nested DRF errors e.g. {geometric_center: {0: ["..."]}}
            const nested = Object.values(val as Record<string, unknown>)
              .flatMap((v) => (Array.isArray(v) ? v : [v]))
              .find((v) => typeof v === "string");
            if (typeof nested === "string") {
              parts.push(`${key}: ${nested}`);
            }
          } else if (typeof val === "string") {
            parts.push(`${key}: ${val}`);
          }
        }
        if (parts.length) {
          message = parts.join("; ");
        }
      }
    }
  } catch {
    /* ignore */
  }
  return { status: resp.status, message, body };
}

export async function restJson<T>(
  method: string,
  path: string,
  token: string,
  body?: unknown,
): Promise<T> {
  const resp = await fetch(`${API_BASE}${path}`, {
    method,
    credentials: "same-origin",
    headers: {
      ...tokenAuthHeaders(token),
      Accept: "application/json",
      ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!resp.ok) {
    throw await parseError(resp);
  }
  if (resp.status === 204) {
    return undefined as T;
  }
  return (await resp.json()) as T;
}

export async function restForm<T>(
  method: string,
  path: string,
  token: string,
  form: FormData,
): Promise<T> {
  const resp = await fetch(`${API_BASE}${path}`, {
    method,
    credentials: "same-origin",
    headers: {
      ...tokenAuthHeaders(token),
      Accept: "application/json",
    },
    body: form,
  });
  if (!resp.ok) {
    throw await parseError(resp);
  }
  if (resp.status === 204) {
    return undefined as T;
  }
  return (await resp.json()) as T;
}

export type CameraPipelineState = {
  enabled: boolean;
  disabledHint: string;
  pipeline: number | null;
  dlspsInstanceId: string | null;
  options: { id: number; name: string }[];
  warnings: string[];
};

export const api = {
  getPipelineOptions: (token: string) =>
    restJson<CameraPipelineState>("GET", "/pipelines", token),
  getCameraPipeline: (token: string, uid: string) =>
    restJson<CameraPipelineState>(
      "GET",
      `/camera/${encodeURIComponent(uid)}/pipeline`,
      token,
    ),
  setCameraPipeline: (token: string, uid: string, pipeline: number | null) =>
    restJson<CameraPipelineState>(
      "PUT",
      `/camera/${encodeURIComponent(uid)}/pipeline`,
      token,
      { pipeline },
    ),
  createCamera: (token: string, data: unknown) =>
    restJson<Record<string, unknown>>("POST", "/camera", token, data),
  updateCamera: (token: string, uid: string, data: unknown) =>
    restJson<Record<string, unknown>>(
      "PUT",
      `/camera/${encodeURIComponent(uid)}`,
      token,
      data,
    ),
  getCamera: (token: string, uid: string) =>
    restJson<Record<string, unknown>>(
      "GET",
      `/camera/${encodeURIComponent(uid)}`,
      token,
    ),
  createSensor: (token: string, data: unknown) =>
    restJson<Record<string, unknown>>("POST", "/sensor", token, data),
  updateSensor: (token: string, uid: string, data: unknown) =>
    restJson<Record<string, unknown>>(
      "PUT",
      `/sensor/${encodeURIComponent(uid)}`,
      token,
      data,
    ),
  getSensor: (token: string, uid: string) =>
    restJson<Record<string, unknown>>(
      "GET",
      `/sensor/${encodeURIComponent(uid)}`,
      token,
    ),
  deleteSensor: (token: string, uid: string) =>
    restJson("DELETE", `/sensor/${encodeURIComponent(uid)}`, token),
  deleteCamera: (token: string, uid: string) =>
    restJson("DELETE", `/camera/${encodeURIComponent(uid)}`, token),
  deleteChild: (token: string, uid: string) =>
    restJson("DELETE", `/child/${encodeURIComponent(uid)}`, token),
  deleteScene: (token: string, uid: string) =>
    restJson("DELETE", `/scene/${encodeURIComponent(uid)}`, token),
  deleteAsset: (token: string, uid: string) =>
    restJson("DELETE", `/asset/${encodeURIComponent(uid)}`, token),
  createChild: (token: string, data: unknown) =>
    restJson<Record<string, unknown>>("POST", "/child", token, data),
  updateChild: (token: string, uid: string, data: unknown) =>
    restJson<Record<string, unknown>>(
      "PUT",
      `/child/${encodeURIComponent(uid)}`,
      token,
      data,
    ),
  getChild: (token: string, uid: string) =>
    restJson<Record<string, unknown>>(
      "GET",
      `/child/${encodeURIComponent(uid)}`,
      token,
    ),
  previewGeospatialTransform: (
    token: string,
    parent: string,
    child: string,
  ) =>
    restJson<{
      translation: number[];
      rotation: number[];
      scale: number[];
      residual_m: number;
    }>("POST", "/childscene/preview-geospatial-transform/", token, {
      parent,
      child,
    }),
  createScene: (token: string, form: FormData) =>
    restForm("POST", "/scene", token, form),
  updateScene: (token: string, uid: string, form: FormData) =>
    restForm("PUT", `/scene/${encodeURIComponent(uid)}`, token, form),
  updateSceneJson: (token: string, uid: string, data: unknown) =>
    restJson("PUT", `/scene/${encodeURIComponent(uid)}`, token, data),
  getScene: (token: string, uid: string) =>
    restJson<Record<string, unknown>>(
      "GET",
      `/scene/${encodeURIComponent(uid)}`,
      token,
    ),
  getScenes: (token: string) =>
    restJson<{ results?: unknown[] } | unknown[]>("GET", "/scenes", token),
  importScene: (token: string, form: FormData) =>
    restForm("POST", "/import-scene/", token, form),
  createAsset: (token: string, form: FormData) =>
    restForm("POST", "/asset", token, form),
  updateAsset: (token: string, uid: string, form: FormData) =>
    restForm("PUT", `/asset/${encodeURIComponent(uid)}`, token, form),
  getAsset: (token: string, uid: string) =>
    restJson<Record<string, unknown>>(
      "GET",
      `/asset/${encodeURIComponent(uid)}`,
      token,
    ),
  getRegions: (token: string, sceneId: string) =>
    restJson<{ results?: unknown[] } | unknown[]>(
      "GET",
      `/regions?scene=${encodeURIComponent(sceneId)}`,
      token,
    ),
  createRegion: (token: string, data: unknown) =>
    restJson<Record<string, unknown>>("POST", "/region", token, data),
  updateRegion: (token: string, uid: string, data: unknown) =>
    restJson<Record<string, unknown>>(
      "PUT",
      `/region/${encodeURIComponent(uid)}`,
      token,
      data,
    ),
  deleteRegion: (token: string, uid: string) =>
    restJson("DELETE", `/region/${encodeURIComponent(uid)}`, token),
  getTripwires: (token: string, sceneId: string) =>
    restJson<{ results?: unknown[] } | unknown[]>(
      "GET",
      `/tripwires?scene=${encodeURIComponent(sceneId)}`,
      token,
    ),
  createTripwire: (token: string, data: unknown) =>
    restJson<Record<string, unknown>>("POST", "/tripwire", token, data),
  updateTripwire: (token: string, uid: string, data: unknown) =>
    restJson<Record<string, unknown>>(
      "PUT",
      `/tripwire/${encodeURIComponent(uid)}`,
      token,
      data,
    ),
  deleteTripwire: (token: string, uid: string) =>
    restJson("DELETE", `/tripwire/${encodeURIComponent(uid)}`, token),
};
