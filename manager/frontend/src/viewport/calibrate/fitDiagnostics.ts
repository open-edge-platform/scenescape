// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { CalculateIntrinsicsResponse } from "../../lib/rest";

/** Residual threshold used when the response omits `outlierThresholdPx`. */
export const FIT_DEFAULT_OUTLIER_THRESHOLD_PX = 10;

/** Minimum pairs for a fit (matches server `MIN_POINTS_FOR_RANSAC`). */
export const FIT_MIN_POINTS_FOR_RANSAC = 4;

export type FitPointState =
  "included" | "rejected" | "flagged" | "above-threshold";

export type FitPointRow = {
  label: string;
  errorPx: number;
  state: FitPointState;
  stateText: string;
};

export type FitDiagnosticsView = {
  status: "good" | "warn";
  summary: string;
  thresholdPx: number;
  rmsPx: number | null;
  rows: FitPointRow[];
  geometryWarnings: string[];
};

const STATE_TEXT: Record<Exclude<FitPointState, "flagged">, string> = {
  included: "included",
  rejected: "rejected by RANSAC",
  "above-threshold": "included, residual above threshold",
};

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function isIndexIn(value: unknown, total: number): value is number {
  return (
    Number.isInteger(value) &&
    (value as number) >= 0 &&
    (value as number) < total
  );
}

/**
 * Build the display model for a fit response. Returns null when the response
 * is malformed (wrong array length, non-finite values, bad indices).
 * `labels` holds one entry per point pair, in pair order.
 */
export function buildFitDiagnostics(
  response: CalculateIntrinsicsResponse | null | undefined,
  labels: string[],
): FitDiagnosticsView | null {
  if (!response || typeof response !== "object") {
    return null;
  }
  const total = labels.length;
  const errors = response.perPointErrors;
  if (
    !Array.isArray(errors) ||
    errors.length !== total ||
    !errors.every(isFiniteNumber)
  ) {
    return null;
  }
  const fitCount = response.fitPointCount;
  if (
    typeof fitCount !== "number" ||
    !Number.isInteger(fitCount) ||
    fitCount < 0 ||
    fitCount > total
  ) {
    return null;
  }
  const rejectedIndices = response.rejectedIndices ?? [];
  if (
    !Array.isArray(rejectedIndices) ||
    !rejectedIndices.every((i) => isIndexIn(i, total))
  ) {
    return null;
  }

  const threshold =
    isFiniteNumber(response.outlierThresholdPx) &&
    response.outlierThresholdPx > 0
      ? response.outlierThresholdPx
      : FIT_DEFAULT_OUTLIER_THRESHOLD_PX;
  const thresholdText = threshold.toFixed(1);
  const rejectionRequested = response.rejectionRequested === true;
  const rejectionApplied = response.rejectionApplied === true;
  const inlierCount = isFiniteNumber(response.ransacInlierCount)
    ? response.ransacInlierCount
    : null;
  const rmsPx = isFiniteNumber(response.rmsError) ? response.rmsError : null;
  const rejected = new Set(rejectedIndices);

  const rows: FitPointRow[] = errors.map((errorPx, i) => {
    let state: FitPointState = "included";
    if (rejected.has(i)) {
      state = rejectionApplied ? "rejected" : "flagged";
    } else if (errorPx > threshold) {
      state = "above-threshold";
    }
    const stateText =
      state === "flagged"
        ? "flagged by RANSAC, included in fallback fit"
        : STATE_TEXT[state];
    return { label: labels[i], errorPx, state, stateText };
  });

  let summary: string;
  if (rejectionApplied) {
    summary =
      `${fitCount} of ${total} point pairs used in fit; ` +
      `${rejected.size} rejected by RANSAC (${thresholdText} px threshold).`;
  } else if (rejectionRequested && inlierCount === null) {
    summary =
      "RANSAC could not estimate a usable inlier set; " +
      `all ${fitCount} point pairs were used in the fit.`;
  } else if (rejectionRequested) {
    summary =
      `RANSAC found only ${inlierCount} usable point pairs; ` +
      `at least ${FIT_MIN_POINTS_FOR_RANSAC} are needed. ` +
      `All ${fitCount} point pairs were used in the fit.`;
  } else {
    summary = `Outlier rejection is off; all ${fitCount} point pairs were used in the fit.`;
  }
  if (rmsPx !== null) {
    summary += ` Fit RMS reprojection error: ${rmsPx.toFixed(2)} px.`;
  }
  const highError = rows.filter((r) => r.state === "above-threshold").length;
  if (highError > 0) {
    summary += ` ${highError} pair(s) have residuals above ${thresholdText} px.`;
  }

  const geometryWarnings = Array.isArray(response.geometryWarnings)
    ? response.geometryWarnings.filter(
        (w): w is string => typeof w === "string" && w.length > 0,
      )
    : [];

  const warn =
    geometryWarnings.length > 0 ||
    rows.some((r) => r.state !== "included") ||
    (rejectionRequested && !rejectionApplied);

  return {
    status: warn ? "warn" : "good",
    summary,
    thresholdPx: threshold,
    rmsPx,
    rows,
    geometryWarnings,
  };
}
