// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { create } from "zustand";

/**
 * Temporary user-test switches. Each key selects one variant of one UI
 * element; the default is the current implementation. Variant branches are
 * marked `// ui-variant: <key>` so they are easy to find and remove.
 */
export interface UiVariants {
  auto: "analytics" | "generate";
  calibrate: "current" | "classic";
  heading: "gizmo" | "numeric" | "both";
}

export type UiVariantKey = keyof UiVariants;

export const DEFAULT_UI_VARIANTS: UiVariants = {
  auto: "analytics",
  calibrate: "current",
  heading: "gizmo",
};

export const UI_VARIANT_OPTIONS: {
  [K in UiVariantKey]: readonly UiVariants[K][];
} = {
  auto: ["analytics", "generate"],
  calibrate: ["current", "classic"],
  heading: ["gizmo", "numeric", "both"],
};

const STORAGE_KEY = "ss_ui_variants";

function load(): UiVariants {
  const out: UiVariants = { ...DEFAULT_UI_VARIANTS };
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "");
    if (parsed && typeof parsed === "object") {
      for (const key of Object.keys(out) as UiVariantKey[]) {
        const value = (parsed as Record<string, unknown>)[key];
        if ((UI_VARIANT_OPTIONS[key] as readonly unknown[]).includes(value)) {
          (out[key] as unknown) = value;
        }
      }
    }
  } catch {
    /* missing, unparsable or storage unavailable: keep defaults */
  }
  return out;
}

function save(variants: UiVariants): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(variants));
  } catch {
    /* private mode / quota */
  }
}

/** Applies `?variants=auto:generate,heading:numeric`; ignores unknown keys and values. */
function applyLink(variants: UiVariants): UiVariants {
  const out: UiVariants = { ...variants };
  const raw = new URLSearchParams(globalThis.location?.search).get("variants");
  let applied = false;
  for (const pair of (raw ?? "").split(",")) {
    const [key, value] = pair
      .trim()
      .split(/:(.*)/s)
      .map((part) => part.trim());
    const known = Object.keys(UI_VARIANT_OPTIONS) as UiVariantKey[];
    const match = known.find((k) => k === key);
    if (!match) continue;
    if (!(UI_VARIANT_OPTIONS[match] as readonly unknown[]).includes(value))
      continue;
    (out[match] as unknown) = value;
    applied = true;
  }
  if (applied) save(out);
  return out;
}

interface UiVariantsStore {
  variants: UiVariants;
  setVariant: <K extends UiVariantKey>(key: K, value: UiVariants[K]) => void;
  reset: () => void;
}

export const useUiVariantsStore = create<UiVariantsStore>()((set, get) => ({
  variants: applyLink(load()),
  setVariant: (key, value) => {
    const variants = { ...get().variants, [key]: value };
    save(variants);
    set({ variants });
  },
  reset: () => {
    const variants = { ...DEFAULT_UI_VARIANTS };
    save(variants);
    set({ variants });
  },
}));

export function useUiVariant<K extends UiVariantKey>(key: K): UiVariants[K] {
  return useUiVariantsStore((s) => s.variants[key]);
}
