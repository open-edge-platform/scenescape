// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { FitState } from "./calibrateStore";

export type FitChipModel = {
  text: string;
  tone: "good" | "warn";
  dimmed: boolean;
};

export type FitStatusLine = {
  text: string;
  tone: "good" | "warn" | "muted";
};

export const FIT_IDLE_TEXT =
  "Place at least 4 matching point pairs to evaluate the fit.";
export const FIT_FAILED_TEXT = "Fit check unavailable.";
export const FIT_UPDATING_TEXT = "Updating…";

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
    view.rmsPx === null ? "Fit" : `Fit ${view.rmsPx.toFixed(1)} px`;
  return {
    text,
    tone: view.status,
    dimmed: fit.status === "stale" || fit.status === "pending",
  };
}

/** One-line status for the Details dialog. */
export function fitStatusLine(fit: FitState): FitStatusLine {
  if (fit.status === "idle") {
    return { text: FIT_IDLE_TEXT, tone: "muted" };
  }
  if (fit.status === "pending" || fit.status === "stale") {
    return { text: FIT_UPDATING_TEXT, tone: "muted" };
  }
  if (!fit.view) {
    return { text: FIT_FAILED_TEXT, tone: "muted" };
  }
  return fit.view.status === "good"
    ? { text: "Good fit", tone: "good" }
    : { text: "Review fit", tone: "warn" };
}
