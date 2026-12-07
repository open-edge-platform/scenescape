// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/** Anchor input helpers for the GLB layer panel. The server re-validates every value. */

import type { GlbAnchor } from "./glbApi";

/** Mirrors glb_state.MAX_ANCHOR_DISTANCE_KM. */
export const MAX_ANCHOR_DISTANCE_KM = 50;
const EARTH_RADIUS_KM = 6371;

export type AnchorDraft = { lat: string; lng: string; heading: string };
export type LatLng = { lat: number; lng: number };

export function anchorToDraft(anchor: GlbAnchor): AnchorDraft {
  return {
    lat: String(anchor.lat),
    lng: String(anchor.lng),
    heading: String(anchor.heading_deg),
  };
}

export function normalizeHeading(deg: number): number {
  return ((deg % 360) + 360) % 360;
}

/** Clockwise angle from north for a pointer offset from the dial centre (screen y grows down). */
export function headingFromOffset(dx: number, dy: number): number {
  return normalizeHeading((Math.atan2(dx, -dy) * 180) / Math.PI);
}

export function parseAnchorDraft(
  draft: AnchorDraft,
): { anchor: GlbAnchor } | { error: string } {
  const lat = Number(draft.lat);
  const lng = Number(draft.lng);
  const heading = Number(draft.heading);
  if (draft.lat.trim() === "" || !(lat >= -90 && lat <= 90)) {
    return { error: "Latitude must be a number between -90 and 90." };
  }
  if (draft.lng.trim() === "" || !(lng >= -180 && lng <= 180)) {
    return { error: "Longitude must be a number between -180 and 180." };
  }
  if (draft.heading.trim() === "" || !Number.isFinite(heading)) {
    return { error: "Heading must be a number of degrees." };
  }
  return { anchor: { lat, lng, heading_deg: normalizeHeading(heading) } };
}

/** Great-circle distance in km, same formula as glb_state._distance_km. */
export function distanceKm(a: LatLng, b: LatLng): number {
  const rad = Math.PI / 180;
  const phi1 = a.lat * rad;
  const phi2 = b.lat * rad;
  const h =
    Math.sin((phi2 - phi1) / 2) ** 2 +
    Math.cos(phi1) * Math.cos(phi2) * Math.sin(((b.lng - a.lng) * rad) / 2) ** 2;
  return 2 * EARTH_RADIUS_KM * Math.asin(Math.min(1, Math.sqrt(h)));
}

/** True when the anchor is farther than the server limit from the saved map centre. */
export function anchorTooFar(anchor: LatLng, center: LatLng | null): boolean {
  return center !== null && distanceKm(anchor, center) > MAX_ANCHOR_DISTANCE_KM;
}
