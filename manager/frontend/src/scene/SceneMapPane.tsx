// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { memo, useEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { fitSceneMapDisplay } from "../lib/legacyBridge";
import { LEGACY_MAP_IDS, notifyMapHostReady } from "../map/legacyMapHost";
import { ReactSceneMap } from "./map/ReactSceneMap";
import type { SceneSensorBootstrap } from "./types";
import "./SceneMapPane.css";

function refitMap(): void {
  fitSceneMapDisplay();
}

type Props = {
  mapUrl?: string | null;
  mapWidth?: number;
  mapHeight?: number;
  sensors?: SceneSensorBootstrap[];
  assetMarkColors?: Record<string, string>;
  setupHelper?: ReactNode;
};

/**
 * Adopts the bootstrap-built map host (`ensureSceneDetailDom`) into the
 * React layout. When ssUseReactMap is set, overlays ReactSceneMap on the
 * map stage only (#map-controls are adopted into the scene header row).
 * Child overlays render inside React `#svgout` (no Snap dual-canvas).
 */
export const SceneMapPane = memo(function SceneMapPane({
  mapUrl = null,
  mapWidth = 1280,
  mapHeight = 720,
  sensors = [],
  assetMarkColors = {},
  setupHelper = null,
}: Props) {
  const slotRef = useRef<HTMLDivElement>(null);
  const [hostReady, setHostReady] = useState(false);
  const [naturalSize, setNaturalSize] = useState<{
    width: number;
    height: number;
  } | null>(null);
  const useReactMap = Boolean(window.ssUseReactMap) && Boolean(mapUrl);

  useEffect(() => {
    // Load the map image ourselves so ReactSceneMap's viewBox / scale math
    // matches the real map (sscape.js may remove the legacy <img>).
    if (!useReactMap || !mapUrl) {
      setNaturalSize(null);
      return;
    }
    let cancelled = false;
    const img = new Image();
    img.onload = () => {
      if (!cancelled && img.naturalWidth > 0 && img.naturalHeight > 0) {
        setNaturalSize({ width: img.naturalWidth, height: img.naturalHeight });
      }
    };
    img.src = mapUrl;
    return () => {
      cancelled = true;
    };
  }, [useReactMap, mapUrl]);

  useEffect(() => {
    const slot = slotRef.current;
    const host = document.getElementById(LEGACY_MAP_IDS.host);
    if (!slot || !host) {
      return;
    }
    slot.appendChild(host);
    host.hidden = false;
    if (useReactMap) {
      document.body.classList.add("ss-use-react-map");
      // Hide ensureSceneDetailDom stub; ReactSceneMap owns hard-contract #svgout.
      host
        .querySelectorAll("svg#svgout, svg.ss-snap-legacy, svg#svgout-snap")
        .forEach((svg) => {
          if (svg.classList.contains("ss-react-scene-map")) {
            return;
          }
          svg.classList.add("display-none");
          svg.setAttribute("aria-hidden", "true");
          if (svg.id === "svgout") {
            svg.id = "svgout-stub";
          }
        });
    }
    notifyMapHostReady();
    setHostReady(true);

    let raf = 0;
    let lastW = -1;
    let lastH = -1;
    const scheduleRefit = () => {
      if (raf) {
        return;
      }
      raf = window.requestAnimationFrame(() => {
        raf = 0;
        const w = Math.round(slot.clientWidth);
        const h = Math.round(slot.clientHeight);
        if (w === lastW && h === lastH && lastW >= 0) {
          return;
        }
        lastW = w;
        lastH = h;
        refitMap();
      });
    };

    window.addEventListener("resize", scheduleRefit);

    let observer: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      observer = new ResizeObserver(() => scheduleRefit());
      observer.observe(slot);
    }

    scheduleRefit();

    return () => {
      if (raf) {
        window.cancelAnimationFrame(raf);
      }
      window.removeEventListener("resize", scheduleRefit);
      observer?.disconnect();
      document.body.classList.remove("ss-use-react-map");
      const stub = host.querySelector("svg#svgout-stub, svg.ss-snap-legacy");
      if (stub && stub.id === "svgout-stub") {
        const reactSvg = host.querySelector("svg.ss-react-scene-map");
        if (!reactSvg || reactSvg.id !== "svgout") {
          stub.id = "svgout";
        }
      }
      const parking = document.getElementById("ss-legacy-map-parking");
      if (parking && host.parentElement === slot) {
        parking.appendChild(host);
        host.hidden = true;
      }
    };
  }, [useReactMap]);

  const host = hostReady ? document.getElementById(LEGACY_MAP_IDS.host) : null;
  const stage = host?.querySelector(".scene-map-stage") ?? null;

  return (
    <div className="ss-scene-map-pane">
      <div ref={slotRef} className="ss-scene-map-slot" />
      {useReactMap && stage && mapUrl && naturalSize
        ? createPortal(
            <div className="ss-react-map-layer">
              <ReactSceneMap
                mapHref={mapUrl}
                mapWidth={naturalSize.width || mapWidth}
                mapHeight={naturalSize.height || mapHeight}
                sensors={sensors}
                assetMarkColors={assetMarkColors}
              />
            </div>,
            stage,
          )
        : null}
      {setupHelper}
    </div>
  );
});
