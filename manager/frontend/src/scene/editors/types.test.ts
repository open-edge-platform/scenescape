// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import { roiFromLoad } from "./types";

describe("roiFromLoad", () => {
  it("keeps the ROI type so a save does not drop it", () => {
    const roi = roiFromLoad({ uuid: "abc", type: "cycleway" }, "scene-1");
    expect(roi?.roiType).toBe("cycleway");
  });

  it("defaults the type to an empty string", () => {
    expect(roiFromLoad({ uuid: "abc" }, "scene-1")?.roiType).toBe("");
  });

  it("rejects entries without a uuid", () => {
    expect(roiFromLoad({ type: "x" }, "scene-1")).toBeNull();
  });
});
