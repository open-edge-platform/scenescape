// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/** Heading helper for GLB layers. The server re-validates every anchor. */

export function normalizeHeading(deg: number): number {
  return ((deg % 360) + 360) % 360;
}
