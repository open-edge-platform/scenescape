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

/** Smallest card width in CSS pixels; keeps the header controls usable. */
export const FEED_CARD_MIN_WIDTH = 340;

/**
 * Card width after dragging the bottom-right corner by (dx, dy).
 * Projects the drag onto the diagonal that keeps the feed aspect ratio.
 */
export function resizeFeedCardWidth(
  originWidth: number,
  dx: number,
  dy: number,
  aspect: number,
): number {
  const inv = 1 / aspect;
  return originWidth + (dx + dy * inv) / (1 + inv * inv);
}

/**
 * Keep a card of the given width fully inside its container at `pos`.
 * The card height is `barHeight` plus the feed area (`width / aspect`).
 */
export function clampFeedCardWidth(
  width: number,
  aspect: number,
  barHeight: number,
  container: FeedCardSize,
  pos: FeedCardPoint,
): number {
  const max = Math.min(
    container.width - pos.x,
    (container.height - pos.y - barHeight) * aspect,
  );
  const min = Math.min(FEED_CARD_MIN_WIDTH, max);
  return Math.max(min, Math.min(max, width));
}

/**
 * Clamp one axis of the feed pan so the image never leaves the pane.
 * An image no larger than the pane is centered.
 */
export function clampFeedPan(
  pan: number,
  paneLen: number,
  displayLen: number,
): number {
  if (displayLen <= paneLen) {
    return (paneLen - displayLen) / 2;
  }
  return Math.min(0, Math.max(paneLen - displayLen, pan));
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
