// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { useCalibrateStore } from "./calibrateStore";
import { calibrationPointColor } from "./colors";
import {
  clampFeedCardPosition,
  type FeedCardPoint,
  feedAspectRatio,
  feedPairLabel,
} from "./feedCard";
import { useCalibrationImage } from "./useCalibrationImage";
import "./CalibrateFeedPane.css";

const ZOOM_FACTOR = 1.1;
const MIN_SCALE = 0.1;
/** Match legacy CamCanvas fit: slightly inset from the pane. */
const FIT_INSET = 0.96;
const FEED_HINT =
  "Scroll to zoom · drag to pan · double-click to add · right-click to delete";

type ViewState = {
  /** User zoom on top of fit-to-pane (1 = fitted). */
  scale: number;
  /** Top-left of the fitted image in pane coordinates. */
  panX: number;
  panY: number;
};

type DragMode =
  | {
      kind: "pan";
      startX: number;
      startY: number;
      originPanX: number;
      originPanY: number;
    }
  | { kind: "point"; index: number };

/** Header drag of the floating card, in client pixels. */
type CardDrag = {
  pointerId: number;
  startX: number;
  startY: number;
  originX: number;
  originY: number;
};

function nearestCamIndex(
  points: [number, number][],
  x: number,
  y: number,
  hitR: number,
): number {
  const lim = hitR * hitR;
  let best = -1;
  let bestD = lim;
  for (let i = 0; i < points.length; i++) {
    const dx = points[i][0] - x;
    const dy = points[i][1] - y;
    const d = dx * dx + dy * dy;
    if (d <= bestD) {
      bestD = d;
      best = i;
    }
  }
  return best;
}

function fitScale(paneW: number, paneH: number, imgW: number, imgH: number): number {
  if (paneW <= 0 || paneH <= 0 || imgW <= 0 || imgH <= 0) {
    return 1;
  }
  return Math.min(paneW / imgW, paneH / imgH) * FIT_INSET;
}

function centerPan(
  paneW: number,
  paneH: number,
  imgW: number,
  imgH: number,
  base: number,
  scale: number,
): Pick<ViewState, "panX" | "panY"> {
  const displayW = imgW * base * scale;
  const displayH = imgH * base * scale;
  return {
    panX: (paneW - displayW) / 2,
    panY: (paneH - displayH) / 2,
  };
}

/**
 * Floating feed card over the 3D view in calibrate mode: live calibration
 * JPEG with point overlay. Wheel zooms, empty drag pans, double-click adds,
 * drag moves a point, right-click removes (legacy CamCanvas behaviour).
 * The header drags the card and toggles collapse.
 */
export function CalibrateFeedPane(): React.JSX.Element {
  const camPoints = useCalibrateStore((s) => s.camPoints);
  const mapPoints = useCalibrateStore((s) => s.mapPoints);
  const sensorId = useCalibrateStore((s) => s.sensorId);
  const addCamPoint = useCalibrateStore((s) => s.addCamPoint);
  const moveCamPoint = useCalibrateStore((s) => s.moveCamPoint);
  const removeCamPointAt = useCalibrateStore((s) => s.removeCamPointAt);
  const optics = useCalibrateStore((s) => s.optics);

  const setFeedImageUrl = useCalibrateStore((s) => s.setFeedImageUrl);
  const { imageUrl, naturalSize } = useCalibrationImage(sensorId, true);
  const imgW = naturalSize?.w || optics?.width || 1000;
  const imgH = naturalSize?.h || optics?.height || 1000;
  const markR = Math.max(imgW, imgH) * 0.008;
  const hitR = Math.max(markR * 4, Math.max(imgW, imgH) * 0.02);

  const paneRef = useRef<HTMLDivElement>(null);
  const dragRef = useRef<DragMode | null>(null);
  const userAdjustedRef = useRef(false);
  const viewRef = useRef<ViewState>({ scale: 1, panX: 0, panY: 0 });
  const baseFitRef = useRef(1);
  const [view, setView] = useState<ViewState>({ scale: 1, panX: 0, panY: 0 });
  const [paneSize, setPaneSize] = useState({ w: 0, h: 0 });
  const [cursor, setCursor] = useState<"crosshair" | "grabbing">("crosshair");
  const cardRef = useRef<HTMLDivElement>(null);
  const cardDragRef = useRef<CardDrag | null>(null);
  const bodyId = useId();
  const [collapsed, setCollapsed] = useState(false);
  /** Null until the user drags; the CSS default corner is used until then. */
  const [cardPos, setCardPos] = useState<FeedCardPoint | null>(null);

  viewRef.current = view;

  useEffect(() => {
    setFeedImageUrl(imageUrl);
    return () => setFeedImageUrl(null);
  }, [imageUrl, setFeedImageUrl]);

  useLayoutEffect(() => {
    const pane = paneRef.current;
    if (!pane) {
      return;
    }
    const apply = () => {
      const w = pane.clientWidth;
      const h = pane.clientHeight;
      setPaneSize((prev) => (prev.w === w && prev.h === h ? prev : { w, h }));
    };
    apply();
    const ro = new ResizeObserver(apply);
    ro.observe(pane);
    return () => ro.disconnect();
  }, []);

  // Keep a dragged card inside the viewport when the viewport or card resizes.
  useLayoutEffect(() => {
    const card = cardRef.current;
    const container = card?.offsetParent as HTMLElement | null | undefined;
    if (!card || !container) {
      return;
    }
    const reclamp = () => {
      setCardPos((prev) => {
        if (!prev) {
          return prev;
        }
        const next = clampFeedCardPosition(
          prev,
          { width: container.clientWidth, height: container.clientHeight },
          { width: card.offsetWidth, height: card.offsetHeight },
        );
        return next.x === prev.x && next.y === prev.y ? prev : next;
      });
    };
    const ro = new ResizeObserver(reclamp);
    ro.observe(container);
    ro.observe(card);
    return () => ro.disconnect();
  }, []);

  // Fit + center when pane or image size changes, until the user pans/zooms.
  useLayoutEffect(() => {
    if (paneSize.w <= 0 || paneSize.h <= 0) {
      return;
    }
    const base = fitScale(paneSize.w, paneSize.h, imgW, imgH);
    baseFitRef.current = base;
    if (userAdjustedRef.current) {
      return;
    }
    const next = {
      scale: 1,
      ...centerPan(paneSize.w, paneSize.h, imgW, imgH, base, 1),
    };
    viewRef.current = next;
    setView(next);
  }, [paneSize.w, paneSize.h, imgW, imgH, imageUrl]);

  const clientToImage = (
    clientX: number,
    clientY: number,
  ): [number, number] => {
    const pane = paneRef.current;
    if (!pane) {
      return [0, 0];
    }
    const rect = pane.getBoundingClientRect();
    const mouseX = clientX - rect.left;
    const mouseY = clientY - rect.top;
    const { scale, panX, panY } = viewRef.current;
    const base = baseFitRef.current;
    const denom = base * scale;
    if (denom <= 0) {
      return [0, 0];
    }
    return [(mouseX - panX) / denom, (mouseY - panY) / denom];
  };

  // Non-passive wheel so we can prevent page scroll while zooming.
  useEffect(() => {
    const pane = paneRef.current;
    if (!pane) {
      return;
    }
    const onWheel = (ev: WheelEvent) => {
      ev.preventDefault();
      const rect = pane.getBoundingClientRect();
      const mouseX = ev.clientX - rect.left;
      const mouseY = ev.clientY - rect.top;
      const prev = viewRef.current;
      const nextScale =
        ev.deltaY < 0
          ? prev.scale * ZOOM_FACTOR
          : prev.scale / ZOOM_FACTOR;
      const scale = Math.max(MIN_SCALE, nextScale);
      const ratio = scale / prev.scale;
      const next: ViewState = {
        scale,
        panX: mouseX - (mouseX - prev.panX) * ratio,
        panY: mouseY - (mouseY - prev.panY) * ratio,
      };
      userAdjustedRef.current = true;
      viewRef.current = next;
      setView(next);
    };
    pane.addEventListener("wheel", onWheel, { passive: false });
    return () => pane.removeEventListener("wheel", onWheel);
  }, []);

  const onDblClick = (ev: React.MouseEvent<HTMLDivElement>) => {
    ev.preventDefault();
    const [x, y] = clientToImage(ev.clientX, ev.clientY);
    if (x < 0 || y < 0 || x > imgW || y > imgH) {
      return;
    }
    addCamPoint([x, y]);
  };

  const onPointerDown = (ev: React.PointerEvent<HTMLDivElement>) => {
    if (ev.button !== 0) {
      return;
    }
    const el = ev.currentTarget;
    const [x, y] = clientToImage(ev.clientX, ev.clientY);
    const idx = nearestCamIndex(
      useCalibrateStore.getState().camPoints,
      x,
      y,
      hitR,
    );
    if (idx >= 0) {
      dragRef.current = { kind: "point", index: idx };
      setCursor("crosshair");
    } else {
      const { panX, panY } = viewRef.current;
      dragRef.current = {
        kind: "pan",
        startX: ev.clientX,
        startY: ev.clientY,
        originPanX: panX,
        originPanY: panY,
      };
      setCursor("grabbing");
    }
    el.setPointerCapture(ev.pointerId);
    ev.preventDefault();
  };

  const onPointerMove = (ev: React.PointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current;
    if (!drag) {
      return;
    }
    if (drag.kind === "pan") {
      const next: ViewState = {
        ...viewRef.current,
        panX: drag.originPanX + (ev.clientX - drag.startX),
        panY: drag.originPanY + (ev.clientY - drag.startY),
      };
      userAdjustedRef.current = true;
      viewRef.current = next;
      setView(next);
      return;
    }
    const [x, y] = clientToImage(ev.clientX, ev.clientY);
    moveCamPoint(drag.index, [
      Math.min(imgW, Math.max(0, x)),
      Math.min(imgH, Math.max(0, y)),
    ]);
  };

  const endDrag = (ev: React.PointerEvent<HTMLDivElement>) => {
    if (!dragRef.current) {
      return;
    }
    dragRef.current = null;
    setCursor("crosshair");
    try {
      ev.currentTarget.releasePointerCapture(ev.pointerId);
    } catch {
      /* already released */
    }
  };

  const onHeaderPointerDown = (ev: React.PointerEvent<HTMLDivElement>) => {
    if (ev.button !== 0 || (ev.target as HTMLElement).closest("button")) {
      return;
    }
    const card = cardRef.current;
    if (!card) {
      return;
    }
    cardDragRef.current = {
      pointerId: ev.pointerId,
      startX: ev.clientX,
      startY: ev.clientY,
      originX: card.offsetLeft,
      originY: card.offsetTop,
    };
    ev.currentTarget.setPointerCapture(ev.pointerId);
    ev.preventDefault();
  };

  const onHeaderPointerMove = (ev: React.PointerEvent<HTMLDivElement>) => {
    const drag = cardDragRef.current;
    const card = cardRef.current;
    const container = card?.offsetParent as HTMLElement | null | undefined;
    if (!drag || !card || !container) {
      return;
    }
    setCardPos(
      clampFeedCardPosition(
        {
          x: drag.originX + ev.clientX - drag.startX,
          y: drag.originY + ev.clientY - drag.startY,
        },
        { width: container.clientWidth, height: container.clientHeight },
        { width: card.offsetWidth, height: card.offsetHeight },
      ),
    );
  };

  const endHeaderDrag = (ev: React.PointerEvent<HTMLDivElement>) => {
    if (!cardDragRef.current) {
      return;
    }
    cardDragRef.current = null;
    try {
      ev.currentTarget.releasePointerCapture(ev.pointerId);
    } catch {
      /* already released */
    }
  };

  const onContextMenu = (ev: React.MouseEvent<HTMLDivElement>) => {
    ev.preventDefault();
    ev.stopPropagation();
    const [x, y] = clientToImage(ev.clientX, ev.clientY);
    const idx = nearestCamIndex(
      useCalibrateStore.getState().camPoints,
      x,
      y,
      hitR,
    );
    if (idx >= 0) {
      removeCamPointAt(idx);
    }
  };

  const pairLabel = feedPairLabel(camPoints.length, mapPoints.length);
  const aspect = feedAspectRatio(naturalSize, optics);
  const toggleLabel = collapsed ? "Expand camera feed" : "Collapse camera feed";

  const base = baseFitRef.current;
  const fittedW = imgW * base;
  const fittedH = imgH * base;

  return (
    <div
      ref={cardRef}
      className={`ss-cal-feed${collapsed ? " is-collapsed" : ""}`}
      role="region"
      aria-label="Camera calibration feed"
      style={
        cardPos ? { left: cardPos.x, top: cardPos.y, right: "auto" } : undefined
      }
    >
      <div
        className="ss-cal-feed-bar"
        onPointerDown={onHeaderPointerDown}
        onPointerMove={onHeaderPointerMove}
        onPointerUp={endHeaderDrag}
        onPointerCancel={endHeaderDrag}
      >
        <span className="ss-cal-feed-title">Camera feed</span>
        <span className="ss-cal-feed-count">{pairLabel}</span>
        <i
          className="bi bi-info-circle ss-cal-feed-info"
          role="img"
          tabIndex={0}
          title={FEED_HINT}
          aria-label={FEED_HINT}
        />
        <button
          type="button"
          className="ss-cal-feed-toggle"
          aria-expanded={!collapsed}
          aria-controls={bodyId}
          aria-label={toggleLabel}
          title={toggleLabel}
          onClick={() => setCollapsed((c) => !c)}
        >
          <i
            className={`bi ${collapsed ? "bi-chevron-down" : "bi-chevron-up"}`}
            aria-hidden="true"
          />
        </button>
      </div>
      <div
        id={bodyId}
        className="ss-cal-feed-body"
        ref={paneRef}
        style={{ aspectRatio: aspect }}
      >
        {imageUrl ? (
          <div
            className="ss-cal-feed-stack is-active"
            style={{
              width: fittedW,
              height: fittedH,
              transform: `translate(${view.panX}px, ${view.panY}px) scale(${view.scale})`,
              cursor,
            }}
            onDoubleClick={onDblClick}
            onPointerDown={onPointerDown}
            onPointerMove={onPointerMove}
            onPointerUp={endDrag}
            onPointerCancel={endDrag}
            onContextMenu={onContextMenu}
            role="presentation"
          >
            <img src={imageUrl} alt="Calibration frame" draggable={false} />
            <svg
              className="ss-cal-feed-overlay"
              viewBox={`0 0 ${imgW} ${imgH}`}
              preserveAspectRatio="none"
            >
              {camPoints.map((pt, i) => (
                <g key={`c-${i}`}>
                  <circle
                    cx={pt[0]}
                    cy={pt[1]}
                    r={markR}
                    fill={calibrationPointColor(i)}
                  />
                  <text
                    x={pt[0] + markR * 1.2}
                    y={pt[1] - markR}
                    fill="#e9eaee"
                    fontSize={markR * 3.2}
                    fontWeight="700"
                  >
                    {i + 1}
                  </text>
                </g>
              ))}
            </svg>
          </div>
        ) : (
          <div className="ss-cal-feed-empty">Waiting for calibration frame…</div>
        )}
      </div>
    </div>
  );
}
