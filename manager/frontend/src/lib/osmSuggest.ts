// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/** Shared transport for "Suggest from OSM" (ROIs and tripwires). */

import { restJson } from "./rest";
import { getCsrfToken } from "./session";

export interface OsmSuggestResult {
  ok: boolean;
  message: string;
}

/**
 * POST an OSM preview request. The view also accepts browser sessions, which
 * DRF checks for CSRF on POST, so the token is sent when one is available.
 */
export function postOsmPreview<T>(
  authToken: string,
  path: string,
  body: unknown,
): Promise<T> {
  const csrf = getCsrfToken();
  return restJson<T>(
    "POST",
    path,
    authToken,
    body,
    csrf ? { "X-CSRFToken": csrf } : {},
  );
}

/** restJson rejects with a RestError ({ status, message, body }), not an Error. */
export function osmErrorMessage(err: unknown, fallback: string): string {
  const raw = (err as { message?: unknown } | null)?.message;
  return typeof raw === "string" && raw ? raw : fallback;
}
