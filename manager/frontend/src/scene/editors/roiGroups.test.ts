// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { beforeEach, describe, expect, it } from "vitest";
import {
  ROI_GROUP_COLOR_PALETTE,
  isDroppedOnSave,
  renameRoiGroup,
  resetRoiGroups,
  resolveRoiGroupColors,
  roiGroupKey,
  setRoiGroupColor,
  setRoiGroupSelected,
  sortedGroupKeys,
} from "./roiGroups";

describe("roiGroups", () => {
  beforeEach(() => resetRoiGroups());

  it("sorts alphabetically with the untyped group last", () => {
    expect(sortedGroupKeys(["road", "", "footway", "road"])).toEqual([
      "footway",
      "road",
      "",
    ]);
    expect(roiGroupKey("  road ")).toBe("road");
  });

  it("assigns distinct sticky palette colors", () => {
    const first = resolveRoiGroupColors(["a", "b"]);
    expect(first.get("a")).toBe(ROI_GROUP_COLOR_PALETTE[0]);
    expect(first.get("b")).toBe(ROI_GROUP_COLOR_PALETTE[1]);
    const second = resolveRoiGroupColors(["b", "c"]);
    expect(second.get("b")).toBe(ROI_GROUP_COLOR_PALETTE[1]);
    expect(second.get("c")).not.toBe(second.get("b"));
  });

  it("honours user overrides and carries state across a rename", () => {
    setRoiGroupColor("a", "#123456");
    setRoiGroupSelected("a", false);
    renameRoiGroup("a", "z");
    expect(resolveRoiGroupColors(["z"]).get("z")).toBe("#123456");
    expect(isDroppedOnSave({ roi_type: "z", osm_derived: true })).toBe(true);
  });

  it("drops only unsaved OSM suggestions of hidden groups on save", () => {
    setRoiGroupSelected("road", false);
    expect(isDroppedOnSave({ roi_type: "road", osm_derived: true })).toBe(true);
    expect(isDroppedOnSave({ roi_type: "road", osm_derived: false })).toBe(
      false,
    );
    expect(isDroppedOnSave({ roi_type: "path", osm_derived: true })).toBe(
      false,
    );
  });
});
