// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/**
 * Load Snap / sscape.js stack only for scene-detail routes.
 * Browse/home/pipelines SPA pages skip these assets.
 */

const SCENE_PATH_RE =
  /^\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\/?/i;

let loading: Promise<void> | null = null;

export function isSceneDetailPath(
  pathname = window.location.pathname,
): boolean {
  return SCENE_PATH_RE.test(pathname);
}

function loadScript(
  src: string,
  options?: { module?: boolean },
): Promise<void> {
  const existing = document.querySelector(
    `script[src="${src}"]`,
  ) as HTMLScriptElement | null;
  if (existing) {
    if (existing.dataset.loaded === "1") {
      return Promise.resolve();
    }
    return new Promise((resolve, reject) => {
      existing.addEventListener("load", () => resolve(), { once: true });
      existing.addEventListener(
        "error",
        () => reject(new Error(`Failed to load ${src}`)),
        { once: true },
      );
    });
  }
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = src;
    script.async = false;
    if (options?.module) {
      script.type = "module";
    }
    script.onload = () => {
      script.dataset.loaded = "1";
      resolve();
    };
    script.onerror = () => reject(new Error(`Failed to load ${src}`));
    document.body.appendChild(script);
  });
}

/**
 * Ensure snap.svg + imagesloaded + glfx + sscape.js are present.
 * No-op when already loaded, path is not scene detail, or React map owns
 * the scene (MQTT/chrome live in TypeScript then).
 */
export async function ensureSceneLegacyScripts(options?: {
  /** When true, skip loading — React map path does not need Snap/sscape. */
  reactMap?: boolean;
}): Promise<void> {
  if (!isSceneDetailPath() || options?.reactMap) {
    return;
  }
  if (typeof window.ssInitSceneMap === "function") {
    return;
  }
  if (loading) {
    return loading;
  }
  loading = (async () => {
    await loadScript("/static/assets/snap.svg-min.js");
    await loadScript("/static/assets/imagesloaded.pkgd.min.js");
    await loadScript("/static/assets/glfx.min.js");
    // sscape.js is an ES module (imports constants/utils/marks/…).
    await loadScript("/static/js/sscape.js", { module: true });
    // Module scripts finish evaluating after load; wait briefly for exports.
    for (let i = 0; i < 40; i += 1) {
      if (typeof window.ssInitSceneMap === "function") {
        return;
      }
      await new Promise((r) => window.setTimeout(r, 25));
    }
  })();
  try {
    await loading;
  } finally {
    loading = null;
  }
}

declare global {
  interface Window {
    ssInitSceneMap?: (attempt?: number) => boolean;
  }
}
