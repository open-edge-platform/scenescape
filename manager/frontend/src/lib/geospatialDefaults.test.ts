// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { afterEach, describe, expect, it, vi } from "vitest";
import {
  DEFAULT_GEO_VIEW,
  isProviderAuthError,
  mapLoadErrorMessage,
  recenterMap,
  resolveGeoView,
  watchGoogleAuthFailure,
  watchProviderFailure,
} from "./geospatialDefaults";

describe("resolveGeoView", () => {
  it("uses the saved center and zoom", () => {
    expect(resolveGeoView({ lat: "47.6", lng: "-122.3", zoom: "17" })).toEqual({
      view: { lat: 47.6, lng: -122.3, zoom: 17 },
      hasSavedCenter: true,
    });
  });

  it("falls back to the world view when nothing is saved", () => {
    const out = resolveGeoView({ lat: "", lng: "", zoom: "" });
    expect(out.hasSavedCenter).toBe(false);
    expect(out.view).toEqual(DEFAULT_GEO_VIEW);
    expect(out.view.zoom).toBeLessThanOrEqual(4);
  });

  it("does not treat blank fields as 0,0", () => {
    expect(
      resolveGeoView({ lat: " ", lng: "5", zoom: "3" }).hasSavedCenter,
    ).toBe(false);
  });

  it("rejects non-numeric and out-of-range coordinates", () => {
    expect(
      resolveGeoView({ lat: "abc", lng: "1", zoom: "3" }).hasSavedCenter,
    ).toBe(false);
    expect(
      resolveGeoView({ lat: "91", lng: "0", zoom: "3" }).hasSavedCenter,
    ).toBe(false);
    expect(
      resolveGeoView({ lat: "0", lng: "181", zoom: "3" }).hasSavedCenter,
    ).toBe(false);
  });

  it("keeps a valid center at 0,0 and defaults a missing zoom", () => {
    const out = resolveGeoView({ lat: "0", lng: "0", zoom: "" });
    expect(out.hasSavedCenter).toBe(true);
    expect(out.view).toEqual({ lat: 0, lng: 0, zoom: 15 });
  });
});

describe("mapLoadErrorMessage", () => {
  it("names the provider", () => {
    expect(mapLoadErrorMessage("mapbox")).toBe(
      "Map couldn't load. Check the Mapbox API key in settings.",
    );
    expect(mapLoadErrorMessage("google")).toContain("Google Maps");
  });
});

describe("isProviderAuthError", () => {
  it("flags rejected keys and tokens", () => {
    expect(isProviderAuthError({ status: 401 })).toBe(true);
    expect(isProviderAuthError({ status: 403 })).toBe(true);
    expect(
      isProviderAuthError(new Error("A valid access token is required")),
    ).toBe(true);
  });

  it("ignores ordinary tile or network errors", () => {
    expect(isProviderAuthError({ status: 404 })).toBe(false);
    expect(isProviderAuthError(new Error("Failed to fetch"))).toBe(false);
    expect(isProviderAuthError(undefined)).toBe(false);
  });
});

describe("recenterMap", () => {
  it("uses jumpTo on Mapbox-style maps (lng, lat order)", () => {
    const jumpTo = vi.fn();
    expect(recenterMap({ jumpTo }, 10, 20, 12)).toBe(true);
    expect(jumpTo).toHaveBeenCalledWith({ center: [20, 10], zoom: 12 });
  });

  it("uses setCenter/setZoom on Google-style maps", () => {
    const setCenter = vi.fn();
    const setZoom = vi.fn();
    expect(recenterMap({ setCenter, setZoom }, 10, 20, 12)).toBe(true);
    expect(setCenter).toHaveBeenCalledWith({ lat: 10, lng: 20 });
    expect(setZoom).toHaveBeenCalledWith(12);
  });

  it("returns false when the map cannot be moved", () => {
    expect(recenterMap({}, 1, 2, 3)).toBe(false);
    expect(recenterMap(null, 1, 2, 3)).toBe(false);
  });
});

describe("watchGoogleAuthFailure", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("installs gm_authFailure, fires onFail, and restores the previous handler", () => {
    const previous = vi.fn();
    const win: { gm_authFailure?: () => void } = { gm_authFailure: previous };
    vi.stubGlobal("window", win);
    const onFail = vi.fn();
    const stop = watchGoogleAuthFailure(onFail);

    win.gm_authFailure?.();
    expect(onFail).toHaveBeenCalledTimes(1);

    stop();
    expect(win.gm_authFailure).toBe(previous);
  });

  it("does not clobber a handler installed after it", () => {
    const win: { gm_authFailure?: () => void } = {};
    vi.stubGlobal("window", win);
    const stop = watchGoogleAuthFailure(vi.fn());
    const later = vi.fn();
    win.gm_authFailure = later;
    stop();
    expect(win.gm_authFailure).toBe(later);
  });
});

describe("watchProviderFailure", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("fires on Google auth failure and on Mapbox 401 errors", () => {
    const win: { gm_authFailure?: () => void } = {};
    vi.stubGlobal("window", win);
    const handlers: Array<(ev: { error?: unknown }) => void> = [];
    const map = {
      on: (_t: string, cb: (ev: { error?: unknown }) => void) =>
        handlers.push(cb),
      off: vi.fn(),
    };
    const onFail = vi.fn();
    const stop = watchProviderFailure(map, onFail);

    win.gm_authFailure?.();
    expect(onFail).toHaveBeenCalledTimes(1);

    handlers[0]({ error: { status: 404 } });
    expect(onFail).toHaveBeenCalledTimes(1);
    handlers[0]({ error: { status: 401 } });
    expect(onFail).toHaveBeenCalledTimes(2);

    stop();
    expect(win.gm_authFailure).toBeUndefined();
    expect(map.off).toHaveBeenCalled();
  });
});
