// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { getCsrfToken, tokenAuthHeaders } from "./session";

export type RestError = {
  status: number;
  message: string;
  body?: unknown;
};

/** Message of a thrown Error or RestError; `fallback` when there is none. */
export function errorMessage(err: unknown, fallback: string): string {
  if (err && typeof err === "object" && "message" in err) {
    const msg = (err as { message?: unknown }).message;
    if (typeof msg === "string" && msg.trim()) {
      return msg;
    }
  }
  return fallback;
}

const API_BASE = "/api/v1";

/** Flatten DRF / import-summary error trees (incl. tuple-shaped resource rows). */
export function flattenRestErrorValue(val: unknown, key?: string): string[] {
  if (val == null || val === false) {
    return [];
  }
  if (typeof val === "string") {
    const text = val.trim();
    if (!text) {
      return [];
    }
    return [key ? `${key}: ${text}` : text];
  }
  if (typeof val === "number" || typeof val === "boolean") {
    return [];
  }
  if (Array.isArray(val)) {
    // Import bulk_create rows are [errors, item] tuples; prefer the errors side.
    if (
      val.length === 2 &&
      val[0] &&
      typeof val[0] === "object" &&
      !Array.isArray(val[0])
    ) {
      const item = val[1];
      const itemName =
        item && typeof item === "object"
          ? String(
              (item as { name?: unknown; sensor_id?: unknown; title?: unknown })
                .name ??
                (item as { sensor_id?: unknown }).sensor_id ??
                (item as { title?: unknown }).title ??
                "",
            ).trim()
          : "";
      const nested = flattenRestErrorValue(val[0], key);
      if (itemName) {
        return nested.map((line) =>
          line.includes(itemName) ? line : `${itemName}: ${line}`,
        );
      }
      return nested;
    }
    return val.flatMap((entry) => flattenRestErrorValue(entry, key));
  }
  if (typeof val === "object") {
    return Object.entries(val as Record<string, unknown>).flatMap(([k, v]) =>
      flattenRestErrorValue(v, k),
    );
  }
  return [];
}

async function parseError(resp: Response): Promise<RestError> {
  let body: unknown;
  let message = resp.statusText || `HTTP ${resp.status}`;
  try {
    body = await resp.json();
    if (body && typeof body === "object") {
      const obj = body as Record<string, unknown>;
      if (typeof obj.detail === "string") {
        message = obj.detail;
      } else if (typeof obj.error === "string") {
        message = obj.error;
      } else if (
        Array.isArray(obj.non_field_errors) &&
        obj.non_field_errors[0]
      ) {
        message = String(obj.non_field_errors[0]);
      } else {
        const parts = flattenRestErrorValue(obj);
        if (parts.length) {
          // Prefer unique actionable lines; keep order stable for UI tests.
          message = Array.from(new Set(parts)).join("; ");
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
  extraHeaders: Record<string, string> = {},
): Promise<T> {
  const resp = await fetch(`${API_BASE}${path}`, {
    method,
    credentials: "same-origin",
    headers: {
      ...tokenAuthHeaders(token),
      ...extraHeaders,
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
  extraHeaders: Record<string, string> = {},
): Promise<T> {
  const resp = await fetch(`${API_BASE}${path}`, {
    method,
    credentials: "same-origin",
    headers: {
      ...tokenAuthHeaders(token),
      ...extraHeaders,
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
  /** Live DLSPS instance state when the API includes it. */
  status?: string | null;
  /** Live DLSPS status/error message when the API includes it. */
  message?: string | null;
  options: { id: number; name: string }[];
  warnings: string[];
};

/** Response from `POST /api/v1/calculateintrinsics`. Diagnostics are optional. */
export type CalculateIntrinsicsResponse = {
  mtx: number[][];
  dist: number[] | number[][];
  euler?: number[];
  position?: number[];
  error?: string;
  rmsError?: number;
  rejectionRequested?: boolean;
  rejectionApplied?: boolean;
  ransacInlierCount?: number | null;
  fitPointCount?: number;
  rejectedIndices?: number[];
  outlierThresholdPx?: number;
  perPointErrors?: number[];
  geometryWarnings?: string[];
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
  /** OpenCV calibrateCamera for ≥6 correspondences (3D viewport calibrate). */
  calculateIntrinsics: (
    token: string,
    data: {
      camPoints: number[][];
      mapPoints: number[][];
      fixIntrinsics: Record<string, boolean>;
      intrinsics: number[][];
      distortion: number[];
      imageSize: [number, number];
      /** Scene map scale (pixels/meter). Omit to use the default threshold. */
      pixelsPerMeter?: number;
      /** Omit to use the server default (true). */
      rejectOutliers?: boolean;
    },
  ) =>
    restJson<CalculateIntrinsicsResponse>(
      "POST",
      "/calculateintrinsics",
      token,
      data,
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
  previewGeospatialTransform: (token: string, parent: string, child: string) =>
    restJson<{
      translation: number[];
      rotation: number[];
      scale: number[];
      residual_m: number;
    }>("POST", "/childscene/preview-geospatial-transform/", token, {
      parent,
      child,
    }),
  getChildLinks: (token: string, sceneUid: string) =>
    restJson<{
      results: { child: string; name: string; transform_source: string }[];
    }>("GET", `/scene/${encodeURIComponent(sceneUid)}/child-links/`, token),
  attachChildren: (token: string, sceneUid: string, children: string[]) =>
    restJson<{
      results: { child: string; name: string; status: string }[];
    }>("POST", `/scene/${encodeURIComponent(sceneUid)}/child-links/`, token, {
      children: children.map((child) => ({ child })),
    }),
  createChildFromArea: (
    token: string,
    sceneUid: string,
    area: {
      name: string;
      min: [number, number];
      max: [number, number];
      move_elements?: boolean;
    },
  ) =>
    restJson<{
      child: string;
      name: string;
      moved: {
        regions: number;
        tripwires: number;
        sensors: number;
        cameras: number;
      };
    }>(
      "POST",
      `/scene/${encodeURIComponent(sceneUid)}/child-links/from-area/`,
      token,
      area,
    ),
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
  /** Atomic region+tripwire replace for scene detail Save. */
  saveSceneGeometry: (
    token: string,
    sceneId: string,
    data: { rois: unknown[]; tripwires: unknown[] },
  ) => {
    // Browser sessions take precedence over the Token header on this view, so CSRF must be sent.
    const csrf = getCsrfToken();
    return restJson<{
      roi_ids?: Record<string, string>;
      trip_ids?: Record<string, string>;
    }>(
      "POST",
      `/scene/${encodeURIComponent(sceneId)}/geometry`,
      token,
      data,
      csrf ? { "X-CSRFToken": csrf } : {},
    );
  },
  /** Upsert one region; other regions and tripwires are not touched. */
  saveSceneRegion: (token: string, sceneId: string, roi: unknown) => {
    const csrf = getCsrfToken();
    return restJson<{ roi_ids?: Record<string, string> }>(
      "POST",
      `/scene/${encodeURIComponent(sceneId)}/region`,
      token,
      roi,
      csrf ? { "X-CSRFToken": csrf } : {},
    );
  },
};
