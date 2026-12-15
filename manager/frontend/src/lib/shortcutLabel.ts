// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

function detectPlatform(): string {
  if (typeof navigator === "undefined") {
    return "";
  }
  const nav = navigator as Navigator & {
    userAgentData?: { platform?: string };
  };
  return nav.userAgentData?.platform || nav.platform || "";
}

/** Open-scene shortcut as shown to the user: "⌘O" on Apple platforms, else "Ctrl+O". */
export function shortcutLabel(platform: string = detectPlatform()): string {
  return /mac|iphone|ipad|ipod/i.test(platform) ? "⌘O" : "Ctrl+O";
}
