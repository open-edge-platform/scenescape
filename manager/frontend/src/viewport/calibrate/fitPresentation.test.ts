// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import type { FitState } from "./calibrateStore";
import type { FitDiagnosticsView } from "./fitDiagnostics";
import {
  FIT_FAILED_TEXT,
  FIT_IDLE_TEXT,
  FIT_UPDATING_TEXT,
  type FitChipModel,
  fitChipModel,
  fitStatusLine,
} from "./fitPresentation";

function view(overrides: Partial<FitDiagnosticsView> = {}): FitDiagnosticsView {
  return {
    status: "good",
    summary: "Fit looks good.",
    thresholdPx: 10,
    rmsPx: 0.8,
    rows: [],
    geometryWarnings: [],
    ...overrides,
  };
}

const IDLE: FitState = { status: "idle", view: null };
const FAILED: FitState = { status: "failed", view: null };

describe("fitChipModel", () => {
  it.each<[string, FitState]>([
    ["idle", IDLE],
    ["failed", FAILED],
    ["pending without a view", { status: "pending", view: null }],
  ])("hides the chip when %s", (_name, fit) => {
    expect(fitChipModel(fit)).toBeNull();
  });

  it.each<[string, FitState, Partial<FitChipModel>]>([
    [
      "ready good shows rms",
      { status: "ready", view: view() },
      { text: "Fit 0.8 px", tone: "good", dimmed: false },
    ],
    [
      "ready warn uses warn tone",
      { status: "ready", view: view({ status: "warn", rmsPx: 12.34 }) },
      { text: "Fit 12.3 px", tone: "warn", dimmed: false },
    ],
    [
      "stale keeps last view dimmed",
      { status: "stale", view: view() },
      { text: "Fit 0.8 px", tone: "good", dimmed: true },
    ],
    [
      "pending keeps last view dimmed",
      { status: "pending", view: view({ status: "warn", rmsPx: 3 }) },
      { text: "Fit 3.0 px", tone: "warn", dimmed: true },
    ],
    [
      "null rms falls back to plain label",
      { status: "ready", view: view({ rmsPx: null }) },
      { text: "Fit", tone: "good", dimmed: false },
    ],
  ])("%s", (_name, fit, expected) => {
    expect(fitChipModel(fit)).toMatchObject(expected);
  });
});

describe("fitStatusLine", () => {
  it.each<[string, FitState, string, string]>([
    ["idle", IDLE, FIT_IDLE_TEXT, "muted"],
    ["failed", FAILED, FIT_FAILED_TEXT, "muted"],
    ["pending", { status: "pending", view: null }, FIT_UPDATING_TEXT, "muted"],
    [
      "stale with view",
      { status: "stale", view: view() },
      FIT_UPDATING_TEXT,
      "muted",
    ],
    [
      "ready good",
      { status: "ready", view: view() },
      "Good fit",
      "good",
    ],
    [
      "ready warn",
      { status: "ready", view: view({ status: "warn" }) },
      "Review fit",
      "warn",
    ],
  ])("%s", (_name, fit, text, tone) => {
    expect(fitStatusLine(fit)).toEqual({ text, tone });
  });
});
