// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { typeGroupColor } from "./typeGroupColor";
import type { TripwireEntity, ViewportEntity } from "./types";

/** Longest tripwire type the backend stores. */
export const TRIPWIRE_TYPE_MAX_LENGTH = 150;

/** Outline color of tripwires with no type. Same as the creation color. */
export const UNGROUPED_TRIPWIRE_COLOR = "#ff9f0a";

/** Group key for a tripwire: its trimmed type, or "" when blank. */
export function tripwireTypeOf(raw: string | null | undefined): string {
  return (raw ?? "").trim();
}

/** Outline color for a tripwire, derived from its type. */
export function tripwireGroupColor(raw: string | null | undefined): string {
  const key = tripwireTypeOf(raw);
  return key ? typeGroupColor(key) : UNGROUPED_TRIPWIRE_COLOR;
}

export type TripwireTypeGroup = { key: string; tripwires: TripwireEntity[] };

/** Tripwires with a named type, grouped by type and sorted alphabetically. */
export function groupTripwiresByType(
  entities: Iterable<ViewportEntity>,
): TripwireTypeGroup[] {
  const groups = new Map<string, TripwireEntity[]>();
  for (const e of entities) {
    if (e.type !== "tripwire") {
      continue;
    }
    const key = tripwireTypeOf(e.tripwireType);
    if (!key) {
      continue;
    }
    const list = groups.get(key);
    if (list) {
      list.push(e);
    } else {
      groups.set(key, [e]);
    }
  }
  return [...groups.keys()]
    .sort((a, b) => a.localeCompare(b))
    .map((key) => ({ key, tripwires: groups.get(key) ?? [] }));
}

/** Tripwires with no type: shown as single rows outside any group. */
export function ungroupedTripwires(
  entities: Iterable<ViewportEntity>,
): TripwireEntity[] {
  const out: TripwireEntity[] = [];
  for (const e of entities) {
    if (e.type !== "tripwire") {
      continue;
    }
    if (!tripwireTypeOf(e.tripwireType)) {
      out.push(e);
    }
  }
  return out;
}
