// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/** Width and height in CSS pixels. */
export interface FeedCardSize {
  width: number;
  height: number;
}

/** Top-left offset in CSS pixels. */
export interface FeedCardPoint {
  x: number;
  y: number;
}

/** Aspect ratio used before the camera image size is known. */
export const FEED_CARD_DEFAULT_ASPECT = 16 / 9;

/**
 * Keep a card fully inside its container.
 * A card larger than the container is pinned to the top-left corner.
 */
export function clampFeedCardPosition(
  pos: FeedCardPoint,
  container: FeedCardSize,
  card: FeedCardSize,
): FeedCardPoint {
  const maxX = Math.max(0, container.width - card.width);
  const maxY = Math.max(0, container.height - card.height);
  return {
    x: Math.min(maxX, Math.max(0, pos.x)),
    y: Math.min(maxY, Math.max(0, pos.y)),
  };
}

/**
 * Width divided by height of the feed image.
 * Uses the natural image size first, then the camera optics size,
 * then a 16:9 default.
 */
export function feedAspectRatio(
  natural: { w: number; h: number } | null | undefined,
  optics: { width: number; height: number } | null | undefined,
): number {
  if (natural && natural.w > 0 && natural.h > 0) {
    return natural.w / natural.h;
  }
  if (optics && optics.width > 0 && optics.height > 0) {
    return optics.width / optics.height;
  }
  return FEED_CARD_DEFAULT_ASPECT;
}

/** Short pair count for the feed card header. */
export function feedPairLabel(camCount: number, mapCount: number): string {
  if (camCount !== mapCount) {
    return `cam ${camCount} / map ${mapCount}`;
  }
  return `${camCount} ${camCount === 1 ? "pair" : "pairs"}`;
}
