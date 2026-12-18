// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import type { CalculateIntrinsicsResponse } from "../../lib/rest";
import {
  buildFitDiagnostics,
  FIT_DEFAULT_OUTLIER_THRESHOLD_PX,
} from "./fitDiagnostics";

const LABELS = ["Point 1", "Point 2", "Point 3", "Point 4"];

function response(
  overrides: Partial<CalculateIntrinsicsResponse> = {},
): CalculateIntrinsicsResponse {
  return {
    mtx: [],
    dist: [],
    rmsError: 0.5,
    rejectionRequested: false,
    rejectionApplied: false,
    ransacInlierCount: null,
    fitPointCount: 4,
    rejectedIndices: [],
    outlierThresholdPx: 10,
    perPointErrors: [0.2, 0.4, 0.3, 0.1],
    geometryWarnings: [],
    ...overrides,
  } as CalculateIntrinsicsResponse;
}

describe("buildFitDiagnostics malformed input", () => {
  it.each([
    ["null response", null, LABELS],
    ["undefined response", undefined, LABELS],
    [
      "error count differs from labels",
      response({ perPointErrors: [0.1, 0.2] }),
      LABELS,
    ],
    [
      "non-finite residual",
      response({ perPointErrors: [0.1, Number.NaN, 0.2, 0.3] }),
      LABELS,
    ],
    [
      "rejected index out of range",
      response({ rejectedIndices: [7] }),
      LABELS,
    ],
    [
      "fit count above point total",
      response({ fitPointCount: 9 }),
      LABELS,
    ],
  ])("returns null for %s", (_name, resp, labels) => {
    expect(buildFitDiagnostics(resp, labels)).toBeNull();
  });
});

describe("buildFitDiagnostics status", () => {
  it.each([
    ["clean fit", response(), "good"],
    [
      "residual above threshold",
      response({ perPointErrors: [0.2, 12, 0.3, 0.1] }),
      "warn",
    ],
    [
      "rejection applied",
      response({
        rejectionRequested: true,
        rejectionApplied: true,
        ransacInlierCount: 3,
        fitPointCount: 3,
        rejectedIndices: [3],
      }),
      "warn",
    ],
    [
      "geometry warning present",
      response({ geometryWarnings: ["Points nearly collinear"] }),
      "warn",
    ],
  ])("%s gives %s", (_name, resp, expected) => {
    expect(buildFitDiagnostics(resp, LABELS)?.status).toBe(expected);
  });
});

describe("buildFitDiagnostics rows", () => {
  it("marks rejected points and keeps the rest included", () => {
    const view = buildFitDiagnostics(
      response({
        rejectionRequested: true,
        rejectionApplied: true,
        ransacInlierCount: 3,
        fitPointCount: 3,
        rejectedIndices: [2],
        perPointErrors: [0.2, 0.4, 30, 0.1],
      }),
      LABELS,
    );
    expect(view?.rows.map((r) => r.state)).toEqual([
      "included",
      "included",
      "rejected",
      "included",
    ]);
    expect(view?.rows[2].stateText).toBe("rejected by RANSAC");
  });

  it("flags rejected points as fallback when rejection was not applied", () => {
    const view = buildFitDiagnostics(
      response({
        rejectionRequested: true,
        rejectionApplied: false,
        rejectedIndices: [1],
      }),
      LABELS,
    );
    expect(view?.rows[1].state).toBe("flagged");
  });

  it("marks points above threshold without rejection", () => {
    const view = buildFitDiagnostics(
      response({ perPointErrors: [11, 0.4, 0.3, 0.1] }),
      LABELS,
    );
    expect(view?.rows[0].state).toBe("above-threshold");
    expect(view?.rows[0].label).toBe("Point 1");
  });
});

describe("buildFitDiagnostics threshold and summary", () => {
  it.each([
    [undefined, FIT_DEFAULT_OUTLIER_THRESHOLD_PX],
    [Number.NaN, FIT_DEFAULT_OUTLIER_THRESHOLD_PX],
    [0, FIT_DEFAULT_OUTLIER_THRESHOLD_PX],
    [6.5, 6.5],
  ])("threshold %p resolves to %p", (value, expected) => {
    const view = buildFitDiagnostics(
      response({ outlierThresholdPx: value as number }),
      LABELS,
    );
    expect(view?.thresholdPx).toBe(expected);
  });

  it("reports too few RANSAC inliers", () => {
    const view = buildFitDiagnostics(
      response({
        rejectionRequested: true,
        rejectionApplied: false,
        ransacInlierCount: 2,
      }),
      LABELS,
    );
    expect(view?.summary).toContain("RANSAC found only 2 usable point pairs");
  });

  it("reports when rejection is off", () => {
    const view = buildFitDiagnostics(response(), LABELS);
    expect(view?.summary).toContain("Outlier rejection is off");
    expect(view?.summary).toContain("RMS reprojection error: 0.50 px");
  });
});
