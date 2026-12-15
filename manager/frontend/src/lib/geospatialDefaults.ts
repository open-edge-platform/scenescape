// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

export type GeoView = { lat: number; lng: number; zoom: number };

/** Wide world view shown when a scene has no saved map center. */
export const DEFAULT_GEO_VIEW: Readonly<GeoView> = {
  lat: 20,
  lng: 0,
  zoom: 3,
};

/** Zoom used when the browser reports the user's position. */
export const GEO_LOCATED_ZOOM = 12;
export const GEO_LOCATION_TIMEOUT_MS = 5000;
/** Zoom for a saved center that has no valid saved zoom. */
const SAVED_CENTER_FALLBACK_ZOOM = 15;

const PROVIDER_LABELS: Record<string, string> = {
  google: "Google Maps",
  mapbox: "Mapbox",
};

export function providerLabel(provider: string): string {
  return PROVIDER_LABELS[provider] ?? "map provider";
}

export function mapLoadErrorMessage(provider: string): string {
  return `Map couldn't load. Check the ${providerLabel(provider)} API key in settings.`;
}

function parseNumber(raw: string): number | null {
  const text = raw.trim();
  if (!text) {
    return null;
  }
  const n = Number(text);
  return Number.isFinite(n) ? n : null;
}

export function isValidLatLng(lat: number, lng: number): boolean {
  return (
    Number.isFinite(lat) &&
    Number.isFinite(lng) &&
    Math.abs(lat) <= 90 &&
    Math.abs(lng) <= 180
  );
}

/**
 * Initial map view from the scene's saved center fields (form strings).
 * Blank or invalid coordinates fall back to {@link DEFAULT_GEO_VIEW}.
 */
export function resolveGeoView(saved: {
  lat: string;
  lng: string;
  zoom: string;
}): { view: GeoView; hasSavedCenter: boolean } {
  const lat = parseNumber(saved.lat);
  const lng = parseNumber(saved.lng);
  if (lat === null || lng === null || !isValidLatLng(lat, lng)) {
    return { view: { ...DEFAULT_GEO_VIEW }, hasSavedCenter: false };
  }
  const zoom = parseNumber(saved.zoom);
  return {
    view: {
      lat,
      lng,
      zoom: zoom !== null && zoom > 0 ? zoom : SAVED_CENTER_FALLBACK_ZOOM,
    },
    hasSavedCenter: true,
  };
}

/** Mapbox GL and Google Maps both expose a center/zoom setter; use whichever exists. */
type RecenterableMap = {
  jumpTo?: (opts: { center: [number, number]; zoom: number }) => void;
  setCenter?: (c: { lat: number; lng: number }) => void;
  setZoom?: (zoom: number) => void;
};

export function recenterMap(
  map: unknown,
  lat: number,
  lng: number,
  zoom: number,
): boolean {
  const m = map as RecenterableMap | null | undefined;
  if (!m) {
    return false;
  }
  if (typeof m.jumpTo === "function") {
    m.jumpTo({ center: [lng, lat], zoom });
    return true;
  }
  if (typeof m.setCenter === "function") {
    m.setCenter({ lat, lng });
    m.setZoom?.(zoom);
    return true;
  }
  return false;
}

const AUTH_ERROR_PATTERN =
  /unauthori[sz]ed|forbidden|access token|api key|invalid key|authentication/i;

/** True for provider errors that mean the key/token was rejected (not a blip). */
export function isProviderAuthError(err: unknown): boolean {
  if (!err || typeof err !== "object") {
    return false;
  }
  const e = err as { status?: unknown; message?: unknown };
  if (e.status === 401 || e.status === 403) {
    return true;
  }
  return typeof e.message === "string" && AUTH_ERROR_PATTERN.test(e.message);
}

type ErrorEmitter = {
  on?: (type: string, cb: (ev: { error?: unknown }) => void) => void;
  off?: (type: string, cb: (ev: { error?: unknown }) => void) => void;
};

/**
 * Report a Google key rejection via the `gm_authFailure` global. Install it
 * before the map loads: Google can report the failure during init.
 */
export function watchGoogleAuthFailure(onFail: () => void): () => void {
  const w = window as unknown as { gm_authFailure?: () => void };
  const previous = w.gm_authFailure;
  w.gm_authFailure = onFail;
  return () => {
    if (w.gm_authFailure === onFail) {
      w.gm_authFailure = previous;
    }
  };
}

/**
 * Report a map that will never draw tiles: Google calls `gm_authFailure` for a
 * bad key; Mapbox emits `error` events with a 401/403. Returns a cleanup.
 */
export function watchProviderFailure(
  map: unknown,
  onFail: () => void,
): () => void {
  const stopGoogle = watchGoogleAuthFailure(onFail);
  const emitter = map as ErrorEmitter | null | undefined;
  const onError = (ev: { error?: unknown }) => {
    if (isProviderAuthError(ev?.error)) {
      onFail();
    }
  };
  emitter?.on?.("error", onError);
  return () => {
    stopGoogle();
    emitter?.off?.("error", onError);
  };
}

/** Resolve with the browser position, or null on deny / timeout / no support. */
export function requestBrowserLocation(): Promise<{
  lat: number;
  lng: number;
} | null> {
  return new Promise((resolve) => {
    if (typeof navigator === "undefined" || !navigator.geolocation) {
      resolve(null);
      return;
    }
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        const { latitude, longitude } = pos.coords;
        resolve(
          isValidLatLng(latitude, longitude)
            ? { lat: latitude, lng: longitude }
            : null,
        );
      },
      () => resolve(null),
      { timeout: GEO_LOCATION_TIMEOUT_MS, maximumAge: 10 * 60 * 1000 },
    );
  });
}
