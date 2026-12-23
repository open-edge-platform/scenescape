// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { beforeEach, describe, expect, test, vi } from "vitest";

const KEY = "ss_ui_variants";
const DEFAULTS = { auto: "analytics", calibrate: "current", heading: "gizmo" };

let storage: Map<string, string>;

async function loadModule() {
  vi.resetModules();
  return import("./uiVariants");
}

beforeEach(() => {
  vi.unstubAllGlobals();
  storage = new Map();
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => storage.get(k) ?? null,
    setItem: (k: string, v: string) => void storage.set(k, v),
  });
});

describe("uiVariants store", () => {
  test("defaults to the current implementation", async () => {
    const { useUiVariantsStore } = await loadModule();
    expect(useUiVariantsStore.getState().variants).toEqual(DEFAULTS);
  });

  test.each([
    ["auto", "generate"],
    ["calibrate", "classic"],
    ["heading", "numeric"],
    ["heading", "both"],
  ] as const)(
    "setVariant(%s, %s) changes only that key",
    async (key, value) => {
      const { useUiVariantsStore } = await loadModule();
      useUiVariantsStore.getState().setVariant(key, value as never);
      expect(useUiVariantsStore.getState().variants).toEqual({
        ...DEFAULTS,
        [key]: value,
      });
    },
  );

  test("reset restores defaults and persists them", async () => {
    const { useUiVariantsStore } = await loadModule();
    useUiVariantsStore.getState().setVariant("auto", "generate");
    useUiVariantsStore.getState().reset();
    expect(useUiVariantsStore.getState().variants).toEqual(DEFAULTS);
    expect(JSON.parse(storage.get(KEY) as string)).toEqual(DEFAULTS);
  });

  test("a saved choice survives a reload", async () => {
    const first = await loadModule();
    first.useUiVariantsStore.getState().setVariant("calibrate", "classic");
    const second = await loadModule();
    expect(second.useUiVariantsStore.getState().variants).toEqual({
      ...DEFAULTS,
      calibrate: "classic",
    });
  });

  test.each([
    ["not json", "{oops"],
    ["not an object", "42"],
    ["null", "null"],
    ["unknown value", JSON.stringify({ ...DEFAULTS, auto: "nope" })],
    ["wrong type", JSON.stringify({ ...DEFAULTS, heading: 3 })],
  ])("stored value that is %s falls back to defaults", async (_n, raw) => {
    storage.set(KEY, raw);
    const { useUiVariantsStore } = await loadModule();
    expect(useUiVariantsStore.getState().variants).toEqual(DEFAULTS);
  });

  test.each([
    ["valid pair", "auto:generate", { auto: "generate" }],
    [
      "two valid pairs",
      "auto:generate,heading:numeric",
      { auto: "generate", heading: "numeric" },
    ],
    ["unknown key", "color:red", {}],
    ["inherited key", "constructor:x", {}],
    ["unknown value", "auto:nope", {}],
    ["empty value", "auto:", {}],
    ["no colon", "auto", {}],
    ["extra colon", "auto:generate:x", {}],
    [
      "mix of good and bad",
      "auto:nope,calibrate:classic,x:y,heading:",
      { calibrate: "classic" },
    ],
  ])(
    "link ?variants=%s applies only known pairs",
    async (_n, raw, expected) => {
      vi.stubGlobal("location", { search: `?variants=${raw}` });
      const { useUiVariantsStore } = await loadModule();
      expect(useUiVariantsStore.getState().variants).toEqual({
        ...DEFAULTS,
        ...expected,
      });
    },
  );

  test("a link choice is saved and wins over the stored one", async () => {
    storage.set(
      KEY,
      JSON.stringify({ ...DEFAULTS, auto: "generate", heading: "both" }),
    );
    vi.stubGlobal("location", { search: "?variants=auto:analytics" });
    const { useUiVariantsStore } = await loadModule();
    const want = { ...DEFAULTS, heading: "both" };
    expect(useUiVariantsStore.getState().variants).toEqual(want);
    expect(JSON.parse(storage.get(KEY) as string)).toEqual(want);
  });

  test("a link with no valid pair leaves storage untouched", async () => {
    vi.stubGlobal("location", { search: "?variants=auto:nope" });
    await loadModule();
    expect(storage.has(KEY)).toBe(false);
  });

  test("a valid key is kept when another key is unknown", async () => {
    storage.set(KEY, JSON.stringify({ auto: "generate", heading: "nope" }));
    const { useUiVariantsStore } = await loadModule();
    expect(useUiVariantsStore.getState().variants).toEqual({
      ...DEFAULTS,
      auto: "generate",
    });
  });
});
