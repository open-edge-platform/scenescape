// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import {
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import { ptzFeedPoints } from "../../lib/ptzPose";
import { useCalibrateStore } from "./calibrateStore";
import { usePTZStore } from "../ptzStore";
import { getViewportState, useViewportStore } from "../store";
import { ProjectionOpacitySlider } from "../ProjectionOpacitySlider";
import { calibrationPointColor } from "./colors";
import {
  clampFeedCardPosition,
  clampFeedCardWidth,
  clampFeedPan,
  type FeedCardPoint,
  feedAspectRatio,
  feedPairLabel,
  resizeFeedCardWidth,
} from "./feedCard";
import {
  type CalibrateCameraOption,
  switchCalibrateCamera,
} from "./calibrateCamera";
import { useCalibrationImage } from "./useCalibrationImage";
import "./CalibrateFeedPane.css";

const ZOOM_FACTOR = 1.1;
/** 1 = fitted to the pane; the feed cannot be zoomed out further. */
const MIN_SCALE = 1;
const MAX_SCALE = 20;
const FEED_HINT =
  "Scroll to zoom · drag to pan when zoomed · double-click to add · right-click to delete";

type DragMode =
  | {
      kind: "pan";
      startX: number;
      startY: number;
      originPanX: number;
      originPanY: number;
    }
  | { kind: "point"; index: number };

type ViewState = {
  /** User zoom on top of fit-to-pane (1 = fitted). */
  scale: number;
  /** Top-left of the fitted image in pane coordinates. */
  panX: number;
  panY: number;
};

/** Header drag of the floating card, in client pixels. */
type CardDrag = {
  pointerId: number;
  startX: number;
  startY: number;
  originX: number;
  originY: number;
};

/** Corner drag that resizes the floating card, in client pixels. */
type CardResize = CardDrag & { originWidth: number };

type Props = {
  cameras: CalibrateCameraOption[];
};

/** Keep the zoomed image covering the pane so the feed never leaves view. */
function clampView(
  view: ViewState,
  paneW: number,
  paneH: number,
  imgW: number,
  imgH: number,
  base: number,
): ViewState {
  return {
    scale: view.scale,
    panX: clampFeedPan(view.panX, paneW, imgW * base * view.scale),
    panY: clampFeedPan(view.panY, paneH, imgH * base * view.scale),
  };
}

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

function fitScale(
  paneW: number,
  paneH: number,
  imgW: number,
  imgH: number,
): number {
  if (paneW <= 0 || paneH <= 0 || imgW <= 0 || imgH <= 0) {
    return 1;
  }
  return Math.min(paneW / imgW, paneH / imgH);
}

/**
 * Floating feed card over the 3D view in calibrate mode: live calibration
 * JPEG with point overlay. Wheel zooms toward the cursor, empty drag pans
 * while zoomed (the feed always covers the pane), double-click adds, drag
 * moves a point, right-click removes. The header switches camera, drags the
 * card and toggles collapse; the bottom-left corner resizes it at the feed
 * aspect ratio.
 */
export function CalibrateFeedPane({ cameras }: Props): React.JSX.Element {
  const cameraId = useCalibrateStore((s) => s.cameraId);
  const camPoints = useCalibrateStore((s) => s.camPoints);
  const mapPoints = useCalibrateStore((s) => s.mapPoints);
  const sensorId = useCalibrateStore((s) => s.sensorId);
  const addCamPoint = useCalibrateStore((s) => s.addCamPoint);
  const moveCamPoint = useCalibrateStore((s) => s.moveCamPoint);
  const removeCamPointAt = useCalibrateStore((s) => s.removeCamPointAt);
  const optics = useCalibrateStore((s) => s.optics);

  const setFeedImageUrl = useCalibrateStore((s) => s.setFeedImageUrl);
  const { imageUrl, naturalSize, frameTimestamp, frameGeneration } =
    useCalibrationImage(sensorId, true);
  const ptz = usePTZStore((s) => (cameraId ? s.cameras[cameraId] : undefined));
  // Points are stored for the home pose: mapped or hidden away from home, read-only then.
  const feedPoints = useMemo(
    () =>
      ptzFeedPoints(ptz, optics, {
        timestamp: frameTimestamp,
        generation: frameGeneration,
      }),
    [ptz, optics, frameTimestamp, frameGeneration],
  );
  const pointsLocked = !feedPoints.visible || feedPoints.map !== null;
  const pointsLockedRef = useRef(pointsLocked);
  pointsLockedRef.current = pointsLocked;
  const imgW = naturalSize?.w || optics?.width || 1000;
  const imgH = naturalSize?.h || optics?.height || 1000;
  const markR = Math.max(imgW, imgH) * 0.008;
  const hitR = Math.max(markR * 4, Math.max(imgW, imgH) * 0.02);

  const aspect = feedAspectRatio(naturalSize, optics);
  const paneRef = useRef<HTMLDivElement>(null);
  const dragRef = useRef<DragMode | null>(null);
  const viewRef = useRef<ViewState>({ scale: 1, panX: 0, panY: 0 });
  const baseFitRef = useRef(1);
  const imgSizeRef = useRef({ w: imgW, h: imgH });
  const aspectRef = useRef(aspect);
  const [view, setView] = useState<ViewState>({ scale: 1, panX: 0, panY: 0 });
  const [paneSize, setPaneSize] = useState({ w: 0, h: 0 });
  const cardRef = useRef<HTMLDivElement>(null);
  const barRef = useRef<HTMLDivElement>(null);
  const cardDragRef = useRef<CardDrag | null>(null);
  const cardResizeRef = useRef<CardResize | null>(null);
  const bodyId = useId();
  const [collapsed, setCollapsed] = useState(false);
  /** Null until the user drags; the CSS default corner is used until then. */
  const [cardPos, setCardPos] = useState<FeedCardPoint | null>(null);
  /** Null until the user resizes; the CSS default width is used until then. */
  const [cardWidth, setCardWidth] = useState<number | null>(null);
  const [panning, setPanning] = useState(false);
  /** Viewport-fixed anchor of the info tooltip; null when hidden. */
  const [hintAt, setHintAt] = useState<{ top: number; right: number } | null>(
    null,
  );

  viewRef.current = view;
  imgSizeRef.current = { w: imgW, h: imgH };
  aspectRef.current = aspect;

  // Picking a camera elsewhere (Outliner, 3D click) retargets the preview.
  const selectedId = useViewportStore((s) => s.selectedId);
  const prevSelectedRef = useRef(selectedId);
  useEffect(() => {
    if (prevSelectedRef.current === selectedId) {
      return;
    }
    prevSelectedRef.current = selectedId;
    const current = useCalibrateStore.getState().cameraId;
    if (
      !selectedId ||
      selectedId === current ||
      !cameras.some((c) => c.id === selectedId)
    ) {
      return;
    }
    if (!switchCalibrateCamera(selectedId, cameras) && current) {
      getViewportState().select(current);
    }
  }, [selectedId, cameras]);

  useEffect(() => {
    setFeedImageUrl(imageUrl, {
      timestamp: frameTimestamp,
      generation: frameGeneration,
    });
    return () => setFeedImageUrl(null);
  }, [imageUrl, frameTimestamp, frameGeneration, setFeedImageUrl]);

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
      setCardWidth((prev) => {
        if (prev == null) {
          return prev;
        }
        const next = clampFeedCardWidth(
          prev,
          aspectRef.current,
          barRef.current?.offsetHeight ?? 0,
          { width: container.clientWidth, height: container.clientHeight },
          { x: card.offsetLeft, y: card.offsetTop },
        );
        return Math.abs(next - prev) < 0.5 ? prev : next;
      });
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

  // Refit when the pane or image size changes, keeping the zoom and pan.
  useLayoutEffect(() => {
    if (paneSize.w <= 0 || paneSize.h <= 0) {
      return;
    }
    const base = fitScale(paneSize.w, paneSize.h, imgW, imgH);
    const ratio = baseFitRef.current > 0 ? base / baseFitRef.current : 1;
    baseFitRef.current = base;
    const prev = viewRef.current;
    const next = clampView(
      { scale: prev.scale, panX: prev.panX * ratio, panY: prev.panY * ratio },
      paneSize.w,
      paneSize.h,
      imgW,
      imgH,
      base,
    );
    viewRef.current = next;
    setView(next);
  }, [paneSize.w, paneSize.h, imgW, imgH]);

  // A different camera starts fitted again.
  useLayoutEffect(() => {
    const next = clampView(
      { scale: 1, panX: 0, panY: 0 },
      paneRef.current?.clientWidth ?? 0,
      paneRef.current?.clientHeight ?? 0,
      imgSizeRef.current.w,
      imgSizeRef.current.h,
      baseFitRef.current,
    );
    viewRef.current = next;
    setView(next);
  }, [sensorId]);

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
        ev.deltaY < 0 ? prev.scale * ZOOM_FACTOR : prev.scale / ZOOM_FACTOR;
      const scale = Math.min(MAX_SCALE, Math.max(MIN_SCALE, nextScale));
      const ratio = scale / prev.scale;
      const next = clampView(
        {
          scale,
          panX: mouseX - (mouseX - prev.panX) * ratio,
          panY: mouseY - (mouseY - prev.panY) * ratio,
        },
        pane.clientWidth,
        pane.clientHeight,
        imgSizeRef.current.w,
        imgSizeRef.current.h,
        baseFitRef.current,
      );
      viewRef.current = next;
      setView(next);
    };
    pane.addEventListener("wheel", onWheel, { passive: false });
    return () => pane.removeEventListener("wheel", onWheel);
  }, []);

  const onDblClick = (ev: React.MouseEvent<HTMLDivElement>) => {
    ev.preventDefault();
    if (pointsLockedRef.current) {
      return;
    }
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
    const idx = pointsLockedRef.current
      ? -1
      : nearestCamIndex(useCalibrateStore.getState().camPoints, x, y, hitR);
    if (idx >= 0) {
      dragRef.current = { kind: "point", index: idx };
    } else {
      const { panX, panY } = viewRef.current;
      dragRef.current = {
        kind: "pan",
        startX: ev.clientX,
        startY: ev.clientY,
        originPanX: panX,
        originPanY: panY,
      };
      setPanning(true);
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
      const pane = paneRef.current;
      if (!pane) {
        return;
      }
      const next = clampView(
        {
          scale: viewRef.current.scale,
          panX: drag.originPanX + (ev.clientX - drag.startX),
          panY: drag.originPanY + (ev.clientY - drag.startY),
        },
        pane.clientWidth,
        pane.clientHeight,
        imgW,
        imgH,
        baseFitRef.current,
      );
      viewRef.current = next;
      setView(next);
      return;
    }
    if (pointsLockedRef.current) {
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
    setPanning(false);
    try {
      ev.currentTarget.releasePointerCapture(ev.pointerId);
    } catch {
      /* already released */
    }
  };

  const onHeaderPointerDown = (ev: React.PointerEvent<HTMLDivElement>) => {
    if (
      ev.button !== 0 ||
      (ev.target as HTMLElement).closest("button, select")
    ) {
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

  const onResizePointerDown = (ev: React.PointerEvent<HTMLDivElement>) => {
    const card = cardRef.current;
    if (ev.button !== 0 || !card) {
      return;
    }
    const origin = { x: card.offsetLeft, y: card.offsetTop };
    // Positioned by left/top; the right edge is held fixed while resizing.
    setCardPos((prev) => prev ?? origin);
    cardResizeRef.current = {
      pointerId: ev.pointerId,
      startX: ev.clientX,
      startY: ev.clientY,
      originX: origin.x,
      originY: origin.y,
      originWidth: card.offsetWidth,
    };
    ev.currentTarget.setPointerCapture(ev.pointerId);
    ev.preventDefault();
  };

  const onResizePointerMove = (ev: React.PointerEvent<HTMLDivElement>) => {
    const drag = cardResizeRef.current;
    const card = cardRef.current;
    const container = card?.offsetParent as HTMLElement | null | undefined;
    if (!drag || !card || !container) {
      return;
    }
    const right = drag.originX + drag.originWidth;
    // Dragging left grows the card, so dx is negated.
    const width = clampFeedCardWidth(
      resizeFeedCardWidth(
        drag.originWidth,
        drag.startX - ev.clientX,
        ev.clientY - drag.startY,
        aspect,
      ),
      aspect,
      barRef.current?.offsetHeight ?? 0,
      // Room to the left of the fixed right edge is the width limit.
      { width: right, height: container.clientHeight },
      { x: 0, y: drag.originY },
    );
    setCardWidth(width);
    setCardPos({ x: right - width, y: drag.originY });
  };

  const endResize = (ev: React.PointerEvent<HTMLDivElement>) => {
    if (!cardResizeRef.current) {
      return;
    }
    cardResizeRef.current = null;
    try {
      ev.currentTarget.releasePointerCapture(ev.pointerId);
    } catch {
      /* already released */
    }
  };

  const onContextMenu = (ev: React.MouseEvent<HTMLDivElement>) => {
    ev.preventDefault();
    ev.stopPropagation();
    if (pointsLockedRef.current) {
      return;
    }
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
  const toggleLabel = collapsed ? "Expand camera feed" : "Collapse camera feed";

  const showHint = (ev: React.SyntheticEvent<HTMLElement>) => {
    const rect = ev.currentTarget.getBoundingClientRect();
    setHintAt({
      top: rect.bottom + 6,
      right: window.innerWidth - rect.right,
    });
  };
  const hideHint = () => setHintAt(null);

  const base = baseFitRef.current;
  const fittedW = imgW * base;
  const fittedH = imgH * base;

  return (
    <div
      ref={cardRef}
      className={`ss-cal-feed${collapsed ? " is-collapsed" : ""}${cardWidth != null ? " is-resized" : ""}`}
      role="region"
      aria-label="Camera calibration feed"
      style={{
        ...(cardPos
          ? { left: cardPos.x, top: cardPos.y, right: "auto" }
          : null),
        ...(cardWidth != null ? { width: cardWidth } : null),
      }}
    >
      <div
        ref={barRef}
        className="ss-cal-feed-bar"
        onPointerDown={onHeaderPointerDown}
        onPointerMove={onHeaderPointerMove}
        onPointerUp={endHeaderDrag}
        onPointerCancel={endHeaderDrag}
      >
        <select
          className="ss-cal-feed-select"
          value={cameraId || ""}
          onChange={(ev) => switchCalibrateCamera(ev.target.value, cameras)}
          aria-label="Select camera to calibrate"
        >
          {cameras.map((c) => (
            <option key={c.id} value={c.id}>
              {c.name}
            </option>
          ))}
        </select>
        <span className="ss-cal-feed-count">{pairLabel}</span>
        <i
          className="bi bi-info-circle ss-cal-feed-info"
          role="img"
          tabIndex={0}
          aria-label={FEED_HINT}
          onPointerEnter={showHint}
          onPointerLeave={hideHint}
          onFocus={showHint}
          onBlur={hideHint}
        />
        {hintAt
          ? createPortal(
              <div
                className="ss-cal-feed-hint"
                role="tooltip"
                style={{ top: hintAt.top, right: hintAt.right }}
              >
                {FEED_HINT}
              </div>,
              document.body,
            )
          : null}
        <ProjectionOpacitySlider
          className="ss-cal-feed-opacity"
          cameraId={cameraId || undefined}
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
              cursor:
                view.scale > 1 ? (panning ? "grabbing" : "grab") : "crosshair",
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
              {camPoints.map((stored, i) => {
                const pt = !feedPoints.visible
                  ? null
                  : feedPoints.map
                    ? feedPoints.map(stored[0], stored[1])
                    : stored;
                if (!pt) {
                  return null;
                }
                return (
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
                );
              })}
            </svg>
          </div>
        ) : (
          <div className="ss-cal-feed-empty">
            Waiting for calibration frame…
          </div>
        )}
      </div>
      {collapsed ? null : (
        <div
          className="ss-cal-feed-resize"
          role="presentation"
          title="Drag to resize"
          onPointerDown={onResizePointerDown}
          onPointerMove={onResizePointerMove}
          onPointerUp={endResize}
          onPointerCancel={endResize}
        />
      )}
    </div>
  );
}
