// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/** Token REST client for the geospatial GLB layer endpoints (manager/backend glb_* views). */

import { restForm, restJson } from "./rest";
import { getCsrfToken } from "./session";

export type GlbAnchor = { lat: number; lng: number; heading_deg: number };
export type GlbFootprint = { width: number; height: number };

export type GlbPreview = {
  token: string;
  preview_url: string;
  footprint_m: GlbFootprint;
  anchor: GlbAnchor;
  px_per_m: number;
};

export type GlbLayer = {
  id: string;
  order: number;
  enabled: boolean;
  name: string;
  filename: string;
  download_url: string;
  anchor: GlbAnchor;
  footprint_m: GlbFootprint;
  preview_url: string | null;
};

export type GlbLayerList = { max_layers: number; layers: GlbLayer[] };

export type GlbLayerCreate = {
  token: string;
  anchor: GlbAnchor;
  enabled: boolean;
  /** Set to replace the staged file of an existing layer instead of adding one. */
  layer_id?: string;
};

export type GlbLayerUpdate = {
  anchor?: GlbAnchor;
  enabled?: boolean;
  name?: string;
};

function layersPath(sceneId: string): string {
  return `/scene/${encodeURIComponent(sceneId)}/geospatial-glbs`;
}

/** Browser sessions take precedence over the Token header on these views, so writes need CSRF. */
function csrfHeader(): Record<string, string> {
  const csrf = getCsrfToken();
  return csrf ? { "X-CSRFToken": csrf } : {};
}

export const glbApi = {
  stagePreview(token: string, sceneId: string, file: File) {
    const form = new FormData();
    form.append("file", file);
    return restForm<GlbPreview>(
      "POST",
      `/scene/${encodeURIComponent(sceneId)}/geospatial-glb-preview`,
      token,
      form,
      csrfHeader(),
    );
  },
  listLayers(token: string, sceneId: string) {
    return restJson<GlbLayerList>("GET", layersPath(sceneId), token);
  },
  createLayer(token: string, sceneId: string, body: GlbLayerCreate) {
    return restJson<GlbLayer>(
      "POST",
      layersPath(sceneId),
      token,
      body,
      csrfHeader(),
    );
  },
  updateLayer(
    token: string,
    sceneId: string,
    layerId: string,
    body: GlbLayerUpdate,
  ) {
    return restJson<GlbLayer>(
      "PUT",
      `${layersPath(sceneId)}/${encodeURIComponent(layerId)}`,
      token,
      body,
      csrfHeader(),
    );
  },
  removeLayer(token: string, sceneId: string, layerId: string) {
    return restJson<{ success: boolean }>(
      "DELETE",
      `${layersPath(sceneId)}/${encodeURIComponent(layerId)}`,
      token,
      undefined,
      csrfHeader(),
    );
  },
  /** Place every layer on the map (true) or take them all off (false). */
  applyAll(token: string, sceneId: string, apply: boolean) {
    return restJson<{ glb_apply_all: boolean }>(
      "PUT",
      `${layersPath(sceneId)}/apply-all`,
      token,
      { apply },
      csrfHeader(),
    );
  },
};
