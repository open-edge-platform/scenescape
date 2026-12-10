// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import type { FitState } from "./calibrateStore";
import type { FitDiagnosticsView } from "./fitDiagnostics";
import {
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
const CHECKING_TEXT = "Checking calibration point fit...";
const FAILED_TEXT =
  "Could not evaluate the calibration fit. Check the point pairs and try again.";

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
      { text: "Fit 0.80 px", tone: "good", dimmed: false },
    ],
    [
      "ready warn uses warn tone",
      { status: "ready", view: view({ status: "warn", rmsPx: 12.34 }) },
      { text: "Fit 12.34 px", tone: "warn", dimmed: false },
    ],
    [
      "stale keeps last view dimmed",
      { status: "stale", view: view() },
      { text: "Fit 0.80 px", tone: "good", dimmed: true },
    ],
    [
      "pending keeps last view dimmed",
      { status: "pending", view: view({ status: "warn", rmsPx: 3 }) },
      { text: "Fit 3.00 px", tone: "warn", dimmed: true },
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
  it.each<[string, FitState, number, number, string, string]>([
    [
      "idle, counts differ",
      IDLE,
      3,
      4,
      "Place matching point pairs in both views (3 camera, 4 map).",
      "muted",
    ],
    [
      "idle, counts match",
      IDLE,
      2,
      2,
      "Add at least 4 matching point pairs to evaluate the calibration fit (2 currently placed).",
      "muted",
    ],
    ["failed", FAILED, 4, 4, FAILED_TEXT, "muted"],
    [
      "pending",
      { status: "pending", view: null },
      4,
      4,
      CHECKING_TEXT,
      "muted",
    ],
    [
      "stale with view",
      { status: "stale", view: view() },
      4,
      4,
      CHECKING_TEXT,
      "muted",
    ],
    [
      "ready good",
      { status: "ready", view: view() },
      4,
      4,
      "Good fit",
      "good",
    ],
    [
      "ready warn",
      { status: "ready", view: view({ status: "warn" }) },
      4,
      4,
      "Review fit",
      "warn",
    ],
  ])("%s", (_name, fit, camCount, mapCount, text, tone) => {
    expect(fitStatusLine(fit, camCount, mapCount)).toEqual({ text, tone });
  });
});
