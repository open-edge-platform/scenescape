// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { beforeEach, describe, expect, it } from "vitest";
import {
  beginSelectArea,
  clearSelectionArea,
  commitSelection,
  getAreaSelectSnapshot,
  getSelectionBoundsMeters,
} from "./areaSelect";

describe("areaSelect", () => {
  beforeEach(() => clearSelectionArea());

  it("arms, then stores normalised bounds on commit", () => {
    beginSelectArea();
    expect(getAreaSelectSnapshot().armed).toBe(true);
    expect(commitSelection([4, 1], [1, 3], 0.1)).toBe(true);
    expect(getAreaSelectSnapshot().armed).toBe(false);
    expect(getSelectionBoundsMeters()).toEqual({
      minX: 1,
      minY: 1,
      maxX: 4,
      maxY: 3,
    });
  });

  it("treats a click-sized drag as no selection", () => {
    beginSelectArea();
    expect(commitSelection([1, 1], [1.01, 1.01], 0.1)).toBe(false);
    expect(getSelectionBoundsMeters()).toBeNull();
  });

  it("clears a previous selection when re-armed or cleared", () => {
    beginSelectArea();
    commitSelection([0, 0], [2, 2], 0.1);
    beginSelectArea();
    expect(getSelectionBoundsMeters()).toBeNull();
    commitSelection([0, 0], [2, 2], 0.1);
    clearSelectionArea();
    expect(getSelectionBoundsMeters()).toBeNull();
  });
});
