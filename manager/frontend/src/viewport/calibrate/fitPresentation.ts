// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { FitState } from "./calibrateStore";
import { FIT_MIN_POINTS_FOR_RANSAC } from "./fitDiagnostics";

export type FitChipModel = {
  text: string;
  tone: "good" | "warn";
  dimmed: boolean;
};

export type FitStatusLine = {
  text: string;
  tone: "good" | "warn" | "muted";
};

const FIT_CHECKING_TEXT = "Checking calibration point fit...";
const FIT_FAILED_TEXT =
  "Could not evaluate the calibration fit. Check the point pairs and try again.";

/** Idle text depends on the point counts in both views. */
function fitIdleText(camCount: number, mapCount: number): string {
  if (camCount !== mapCount) {
    return `Place matching point pairs in both views (${camCount} camera, ${mapCount} map).`;
  }
  return (
    `Add at least ${FIT_MIN_POINTS_FOR_RANSAC} matching point pairs to evaluate ` +
    `the calibration fit (${camCount} currently placed).`
  );
}

/**
 * Toolbar chip for the fit check. Returns null when there is nothing to show.
 * A stale or pending view stays visible but dimmed.
 */
export function fitChipModel(fit: FitState): FitChipModel | null {
  if (fit.status === "idle" || fit.status === "failed" || !fit.view) {
    return null;
  }
  const { view } = fit;
  const text =
    view.rmsPx === null ? "Fit" : `Fit ${view.rmsPx.toFixed(2)} px`;
  return {
    text,
    tone: view.status,
    dimmed: fit.status === "stale" || fit.status === "pending",
  };
}

/** One-line status for the Details dialog. Counts come from the store. */
export function fitStatusLine(
  fit: FitState,
  camCount: number,
  mapCount: number,
): FitStatusLine {
  if (fit.status === "idle") {
    return { text: fitIdleText(camCount, mapCount), tone: "muted" };
  }
  if (fit.status === "pending" || fit.status === "stale") {
    return { text: FIT_CHECKING_TEXT, tone: "muted" };
  }
  if (!fit.view) {
    return { text: FIT_FAILED_TEXT, tone: "muted" };
  }
  return fit.view.status === "good"
    ? { text: "Good fit", tone: "good" }
    : { text: "Review fit", tone: "warn" };
}
