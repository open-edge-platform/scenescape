// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import {
  clampFeedCardPosition,
  FEED_CARD_DEFAULT_ASPECT,
  feedAspectRatio,
  feedPairLabel,
} from "./feedCard";

const CONTAINER = { width: 800, height: 600 };
const CARD = { width: 200, height: 150 };

describe("clampFeedCardPosition", () => {
  it.each<[string, { x: number; y: number }, { x: number; y: number }]>([
    ["keeps an inside position", { x: 100, y: 50 }, { x: 100, y: 50 }],
    ["clamps negative x to 0", { x: -40, y: 50 }, { x: 0, y: 50 }],
    ["clamps negative y to 0", { x: 100, y: -5 }, { x: 100, y: 0 }],
    ["clamps past the right edge", { x: 900, y: 50 }, { x: 600, y: 50 }],
    ["clamps past the bottom edge", { x: 100, y: 700 }, { x: 100, y: 450 }],
    ["accepts the exact far corner", { x: 600, y: 450 }, { x: 600, y: 450 }],
  ])("%s", (_name, pos, expected) => {
    expect(clampFeedCardPosition(pos, CONTAINER, CARD)).toEqual(expected);
  });

  it("pins a card larger than the container to the origin", () => {
    const big = { width: 1000, height: 700 };
    expect(clampFeedCardPosition({ x: 50, y: 50 }, CONTAINER, big)).toEqual({
      x: 0,
      y: 0,
    });
  });
});

describe("feedAspectRatio", () => {
  it.each<
    [
      string,
      { w: number; h: number } | null,
      { width: number; height: number } | null,
      number,
    ]
  >([
    ["prefers the natural size", { w: 1920, h: 1080 }, null, 1920 / 1080],
    [
      "prefers the natural size over optics",
      { w: 800, h: 600 },
      { width: 1280, height: 720 },
      800 / 600,
    ],
    [
      "falls back to optics when natural is missing",
      null,
      { width: 1280, height: 720 },
      1280 / 720,
    ],
    [
      "ignores a zero-size natural box",
      { w: 0, h: 0 },
      { width: 640, height: 480 },
      640 / 480,
    ],
    [
      "defaults to 16:9 when nothing is known",
      null,
      null,
      FEED_CARD_DEFAULT_ASPECT,
    ],
  ])("%s", (_name, natural, optics, expected) => {
    expect(feedAspectRatio(natural, optics)).toBeCloseTo(expected);
  });
});

describe("feedPairLabel", () => {
  it.each<[string, number, number, string]>([
    ["zero pairs", 0, 0, "0 pairs"],
    ["one pair", 1, 1, "1 pair"],
    ["several pairs", 4, 4, "4 pairs"],
    ["unequal counts", 3, 4, "cam 3 / map 4"],
    ["unequal with zero map points", 2, 0, "cam 2 / map 0"],
  ])("%s", (_name, cam, map, expected) => {
    expect(feedPairLabel(cam, map)).toBe(expected);
  });
});
