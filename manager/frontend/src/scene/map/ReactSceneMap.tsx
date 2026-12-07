// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import {
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import {
  getRoiList,
  getTripwireList,
  removeRoi,
  replaceRoiPoints,
  replaceTripPoints,
  subscribeGeometry,
  upsertRoiMeta,
  upsertTripMeta,
  type GeometryPoint,
  type RoiGeometry,
  type TripwireGeometry,
} from "./geometryModel";
import {
  metersToPixels,
  pixelsToMeters,
  readMapScale,
  readSceneYMax,
} from "./coords";
import { reapplyRoiColors } from "../../lib/legacyBridge";
import {
  getRoiGroupsVersion,
  isRoiGroupDeselected,
  roiGroupColor,
  roiGroupKey,
  subscribeRoiGroups,
} from "../editors/roiGroups";
import {
  clearSelectionArea,
  commitSelection,
  getAreaSelectSnapshot,
  getSelectionBoundsMeters,
  subscribeAreaSelect,
  type SelectionBounds,
} from "./areaSelect";
import {
  EDGE_INSERT_THRESHOLD_PX,
  RIGHT_DOUBLE_CLICK_MS,
  closestEdge,
  dropPicksFor,
  insertVertex,
  mergeRings,
  nextMergePicks,
  removeVertex,
  type MergePick,
} from "./roiEdit";
import { SensorLayer } from "./SensorLayer";
import { MarksLayer } from "./MarksLayer";
import { ChildOverlaysLayer } from "./ChildOverlaysLayer";
import type { SceneSensorBootstrap } from "../types";
import "./reactSceneMap.css";

type Mode = "idle" | "add-roi" | "add-trip";

type Props = {
  mapHref: string;
  mapWidth: number;
  mapHeight: number;
  sensors?: SceneSensorBootstrap[];
  assetMarkColors?: Record<string, string>;
};

function newTempId(): string {
  return `tmp${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
}

function rectFromBounds(bounds: SelectionBounds): GeometryPoint[] {
  return [
    [bounds.minX, bounds.minY],
    [bounds.maxX, bounds.minY],
    [bounds.maxX, bounds.maxY],
    [bounds.minX, bounds.maxY],
  ];
}

function centroidInBounds(
  points: GeometryPoint[],
  bounds: SelectionBounds,
): boolean {
  if (!points.length) {
    return false;
  }
  const cx = points.reduce((sum, p) => sum + p[0], 0) / points.length;
  const cy = points.reduce((sum, p) => sum + p[1], 0) / points.length;
  return (
    cx >= bounds.minX &&
    cx <= bounds.maxX &&
    cy >= bounds.minY &&
    cy <= bounds.maxY
  );
}

function createRoiFromPoints(points: GeometryPoint[]): void {
  const uuid = newTempId();
  upsertRoiMeta(uuid, {
    title: "",
    points,
    volumetric: false,
    height: 1,
    buffer_size: 0,
    range_max: 10,
    sectors: [
      { color: "green", color_min: 0 },
      { color: "yellow", color_min: 2 },
      { color: "red", color_min: 5 },
    ],
  });
  window.dispatchEvent(
    new CustomEvent("ss-roi-form-add", {
      detail: {
        svgId: `roi_${uuid}`,
        uuid,
        title: "",
      },
    }),
  );
}

/** Extra viewBox room so marker labels above/beside edge sensors aren't clipped. */
const MAP_LABEL_PAD = {
  top: 32,
  right: 72,
  bottom: 12,
  left: 72,
} as const;

function paddedMapViewBox(width: number, height: number): string {
  const w = width + MAP_LABEL_PAD.left + MAP_LABEL_PAD.right;
  const h = height + MAP_LABEL_PAD.top + MAP_LABEL_PAD.bottom;
  return `${-MAP_LABEL_PAD.left} ${-MAP_LABEL_PAD.top} ${w} ${h}`;
}

const MapBitmap = memo(function MapBitmap({
  href,
  width,
  height,
}: {
  href: string;
  width: number;
  height: number;
}) {
  return (
    <image
      href={href}
      x={0}
      y={0}
      width={width}
      height={height}
      preserveAspectRatio="none"
    />
  );
});

/** Match sscape.js updateArrow: perpendicular flag points toward +1 flow. */
function tripDirectionDecor(
  p0: [number, number],
  p1: [number, number],
  flagLen = 22,
): {
  arrow: { x1: number; y1: number; x2: number; y2: number };
  head: string;
} | null {
  const vx = p1[0] - p0[0];
  const vy = p1[1] - p0[1];
  const mag = Math.hypot(vx, vy);
  if (mag < 1) {
    return null;
  }
  const ax = (-flagLen * vy) / mag;
  const ay = (flagLen * vx) / mag;
  const midX = (p0[0] + p1[0]) / 2;
  const midY = (p0[1] + p1[1]) / 2;
  const tipX = midX + ax;
  const tipY = midY + ay;
  const ux = ax / flagLen;
  const uy = ay / flagLen;
  const px = -uy;
  const py = ux;
  const head = [
    `${tipX},${tipY}`,
    `${tipX - ux * 8 + px * 4},${tipY - uy * 8 + py * 4}`,
    `${tipX - ux * 8 - px * 4},${tipY - uy * 8 - py * 4}`,
  ].join(" ");
  return {
    arrow: { x1: midX, y1: midY, x2: tipX, y2: tipY },
    head,
  };
}

function polyLabelPoint(pts: [number, number][]): [number, number] | null {
  if (!pts.length) {
    return null;
  }
  let x = 0;
  let y = 0;
  pts.forEach((p) => {
    x += p[0];
    y += p[1];
  });
  return [x / pts.length, y / pts.length];
}

/**
 * React SVG scene map — draw/edit ROI polygons and tripwires.
 * Enabled when window.ssUseReactMap is true (set from SceneDetailPage).
 * Bitmap is memoized so geometry edits do not reload the map image.
 */
export const ReactSceneMap = memo(function ReactSceneMap({
  mapHref,
  mapWidth,
  mapHeight,
  sensors = [],
  assetMarkColors = {},
}: Props) {
  const [rois, setRois] = useState<RoiGeometry[]>(() => getRoiList());
  const [trips, setTrips] = useState<TripwireGeometry[]>(() =>
    getTripwireList(),
  );
  const [mode, setMode] = useState<Mode>("idle");
  const [draft, setDraft] = useState<GeometryPoint[]>([]);
  const area = useSyncExternalStore(subscribeAreaSelect, getAreaSelectSnapshot);
  useSyncExternalStore(subscribeRoiGroups, getRoiGroupsVersion);
  const [areaDrag, setAreaDrag] = useState<{
    a: [number, number];
    b: [number, number];
  } | null>(null);
  const [mergePicks, setMergePicks] = useState<MergePick[]>([]);
  /** Match Snap: vertices are editable only after double-clicking one ROI. */
  const [editingRoiUuid, setEditingRoiUuid] = useState<string | null>(null);
  const lastRightClick = useRef<Record<string, number>>({});
  const vertexDragged = useRef(false);
  const scale = readMapScale();
  const sceneYMax = mapHeight || readSceneYMax(mapHeight);

  useEffect(
    () =>
      subscribeGeometry(() => {
        setRois(getRoiList());
        setTrips(getTripwireList());
      }),
    [],
  );

  // React remounts wipe inline occupancy fills — re-apply after geometry paint.
  useEffect(() => {
    reapplyRoiColors();
  }, [rois]);

  useEffect(() => {
    const startRoi = () => {
      // Match main: a finished Select Area box becomes a rectangular ROI
      // instead of starting click-by-click polygon drawing.
      const bounds = getSelectionBoundsMeters();
      if (bounds) {
        createRoiFromPoints(rectFromBounds(bounds));
        clearSelectionArea();
        setMode("idle");
        setDraft([]);
        setEditingRoiUuid(null);
        setMergePicks([]);
        return;
      }
      setMode("add-roi");
      setDraft([]);
      setEditingRoiUuid(null);
      setMergePicks([]);
    };
    const startTrip = () => {
      setMode("add-trip");
      setDraft([]);
      setEditingRoiUuid(null);
      setMergePicks([]);
    };
    const onClick = (ev: Event) => {
      const t = ev.target as HTMLElement | null;
      if (!t) {
        return;
      }
      const btn = t.closest(
        "#new-roi, #empty-new-roi, #new-tripwire, #empty-new-tripwire",
      ) as HTMLElement | null;
      if (!btn) {
        return;
      }
      ev.preventDefault();
      if (btn.id.includes("trip")) {
        startTrip();
      } else {
        startRoi();
      }
    };
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key !== "Backspace") {
        return;
      }
      const bounds = getSelectionBoundsMeters();
      if (!bounds) {
        return;
      }
      const tag = (document.activeElement?.tagName || "").toUpperCase();
      if (
        tag === "INPUT" ||
        tag === "TEXTAREA" ||
        (document.activeElement as HTMLElement | null)?.isContentEditable
      ) {
        return;
      }
      ev.preventDefault();
      const matched = getRoiList().filter((roi) =>
        centroidInBounds(roi.points, bounds),
      );
      if (!matched.length) {
        clearSelectionArea();
        return;
      }
      if (
        !window.confirm(`Delete ${matched.length} ROI(s) in the selected area?`)
      ) {
        return;
      }
      matched.forEach((roi) => {
        removeRoi(roi.uuid);
        window.dispatchEvent(
          new CustomEvent("ss-roi-row-drop", { detail: { uuid: roi.uuid } }),
        );
      });
      setEditingRoiUuid(null);
      setMergePicks([]);
      clearSelectionArea();
    };
    document.addEventListener("click", onClick, true);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("click", onClick, true);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, []);

  const toPx = useCallback(
    (p: GeometryPoint): [number, number] =>
      metersToPixels(p[0], p[1], scale, sceneYMax),
    [scale, sceneYMax],
  );

  const onSvgClick = (ev: React.MouseEvent<SVGSVGElement>) => {
    if (mode === "idle") {
      return;
    }
    const svg = ev.currentTarget;
    const pt = svg.createSVGPoint();
    pt.x = ev.clientX;
    pt.y = ev.clientY;
    const ctm = svg.getScreenCTM();
    if (!ctm) {
      return;
    }
    const loc = pt.matrixTransform(ctm.inverse());
    const meters = pixelsToMeters(loc.x, loc.y, scale, sceneYMax);

    if (mode === "add-roi") {
      if (draft.length >= 3) {
        const first = toPx(draft[0]);
        const dx = loc.x - first[0];
        const dy = loc.y - first[1];
        if (Math.hypot(dx, dy) < 12) {
          createRoiFromPoints(draft);
          setDraft([]);
          setMode("idle");
          return;
        }
      }
      setDraft((d) => [...d, meters]);
      return;
    }

    if (mode === "add-trip") {
      const next = [...draft, meters];
      if (next.length >= 2) {
        const uuid = newTempId();
        upsertTripMeta(uuid, { title: "", points: next.slice(0, 2) });
        window.dispatchEvent(
          new CustomEvent("ss-tripwire-form-add", {
            detail: { svgId: `tripwire_${uuid}`, uuid, title: "" },
          }),
        );
        setDraft([]);
        setMode("idle");
      } else {
        setDraft(next);
      }
    }
  };

  const svgPoint = (
    svg: SVGSVGElement,
    ev: { clientX: number; clientY: number },
  ): [number, number] | null => {
    const pt = svg.createSVGPoint();
    pt.x = ev.clientX;
    pt.y = ev.clientY;
    const ctm = svg.getScreenCTM();
    if (!ctm) {
      return null;
    }
    const loc = pt.matrixTransform(ctm.inverse());
    return [loc.x, loc.y];
  };

  const onAreaDown = (ev: React.MouseEvent<SVGSVGElement>) => {
    if (!area.armed) {
      return;
    }
    const start = svgPoint(ev.currentTarget, ev);
    if (!start) {
      return;
    }
    ev.preventDefault();
    setAreaDrag({ a: start, b: start });
  };

  const onAreaMove = (ev: React.MouseEvent<SVGSVGElement>) => {
    if (!areaDrag) {
      return;
    }
    const cur = svgPoint(ev.currentTarget, ev);
    if (cur) {
      setAreaDrag({ a: areaDrag.a, b: cur });
    }
  };

  const onAreaUp = () => {
    if (!areaDrag) {
      return;
    }
    const a = pixelsToMeters(areaDrag.a[0], areaDrag.a[1], scale, sceneYMax);
    const b = pixelsToMeters(areaDrag.b[0], areaDrag.b[1], scale, sceneYMax);
    setAreaDrag(null);
    commitSelection(a, b, 4 / scale);
  };

  const requestRoiRemove = (uuid: string) => {
    window.dispatchEvent(
      new CustomEvent("ss-roi-remove-request", { detail: { uuid } }),
    );
  };

  /** Right-click a vertex removes it; a region can't keep fewer than three. */
  const deleteRoiVertex = (roi: RoiGeometry, index: number) => {
    if (vertexDragged.current || editingRoiUuid !== roi.uuid) {
      return;
    }
    const next = removeVertex(roi.points, index);
    if (!next) {
      requestRoiRemove(roi.uuid);
      return;
    }
    setMergePicks((picks) => dropPicksFor(picks, roi.uuid));
    replaceRoiPoints(roi.uuid, next);
  };

  /** Two quick right-clicks on a region delete it. */
  const onRoiContextMenu = (ev: React.MouseEvent, uuid: string) => {
    ev.preventDefault();
    ev.stopPropagation();
    const now = Date.now();
    if (now - (lastRightClick.current[uuid] ?? 0) <= RIGHT_DOUBLE_CLICK_MS) {
      lastRightClick.current[uuid] = 0;
      if (editingRoiUuid === uuid) {
        setEditingRoiUuid(null);
        setMergePicks([]);
      }
      requestRoiRemove(uuid);
      return;
    }
    lastRightClick.current[uuid] = now;
  };

  /** Double-click toggles vertex handles for one ROI (Snap editPolygon parity). */
  const onRoiDoubleClick = (
    ev: React.MouseEvent<SVGPolygonElement>,
    uuid: string,
  ) => {
    if (mode !== "idle" || area.armed) {
      return;
    }
    ev.preventDefault();
    ev.stopPropagation();
    setMergePicks([]);
    setEditingRoiUuid((cur) => (cur === uuid ? null : uuid));
  };

  /** Click near a region's edge to add a vertex there (edit mode only). */
  const onRoiClick = (
    ev: React.MouseEvent<SVGPolygonElement>,
    roi: RoiGeometry,
  ) => {
    if (
      mode !== "idle" ||
      area.armed ||
      ev.ctrlKey ||
      ev.metaKey ||
      editingRoiUuid !== roi.uuid
    ) {
      return;
    }
    const svg = ev.currentTarget.ownerSVGElement;
    const click = svg ? svgPoint(svg, ev) : null;
    const ctm = svg?.getScreenCTM();
    if (!click || !ctm || ctm.a === 0) {
      return;
    }
    const hit = closestEdge(roi.points.map(toPx), click);
    if (!hit || hit.distance > EDGE_INSERT_THRESHOLD_PX / Math.abs(ctm.a)) {
      return;
    }
    ev.stopPropagation();
    const x = Math.min(Math.max(hit.point[0], 0), mapWidth || hit.point[0]);
    const y = Math.min(Math.max(hit.point[1], 0), sceneYMax);
    setMergePicks((picks) => dropPicksFor(picks, roi.uuid));
    replaceRoiPoints(
      roi.uuid,
      insertVertex(
        roi.points,
        hit.index,
        pixelsToMeters(x, y, scale, sceneYMax) as GeometryPoint,
      ),
    );
  };

  /** Ctrl/Cmd+click picks vertices to merge: two on one region, then two on another. */
  const pickMergeVertex = (uuid: string, index: number) => {
    if (vertexDragged.current || editingRoiUuid !== uuid) {
      return;
    }
    const { picks, ready } = nextMergePicks(mergePicks, { uuid, index });
    if (!ready) {
      setMergePicks(picks);
      return;
    }
    setMergePicks([]);
    const roiA = rois.find((r) => r.uuid === picks[0].uuid);
    const roiB = rois.find((r) => r.uuid === picks[2].uuid);
    const ring =
      roiA && roiB
        ? mergeRings(
            roiA.points.map(toPx),
            [picks[0].index, picks[1].index],
            roiB.points.map(toPx),
            [picks[2].index, picks[3].index],
          )
        : null;
    if (!roiA || !roiB || !ring) {
      window.alert(
        "Those regions can't be joined into one shape. If they are apart, pick the " +
          "vertices on the sides that face each other.",
      );
      return;
    }
    replaceRoiPoints(
      roiA.uuid,
      ring.map(
        (p) => pixelsToMeters(p[0], p[1], scale, sceneYMax) as GeometryPoint,
      ),
    );
    window.dispatchEvent(
      new CustomEvent("ss-roi-row-drop", { detail: { uuid: roiB.uuid } }),
    );
  };

  const dragVertex = (
    kind: "roi" | "trip",
    uuid: string,
    index: number,
    ev: React.MouseEvent,
  ) => {
    // Right-click deletes and Ctrl/Cmd+click picks for merging; neither drags.
    if (ev.button !== 0 || ev.ctrlKey || ev.metaKey) {
      return;
    }
    if (kind === "roi" && editingRoiUuid !== uuid) {
      return;
    }
    ev.stopPropagation();
    ev.preventDefault();
    const svg = (ev.target as SVGElement).ownerSVGElement;
    if (!svg) {
      return;
    }
    const startX = ev.clientX;
    const startY = ev.clientY;
    vertexDragged.current = false;
    const move = (e: MouseEvent) => {
      if (Math.hypot(e.clientX - startX, e.clientY - startY) > 2) {
        vertexDragged.current = true;
      }
      const pt = svg.createSVGPoint();
      pt.x = e.clientX;
      pt.y = e.clientY;
      const ctm = svg.getScreenCTM();
      if (!ctm) {
        return;
      }
      const loc = pt.matrixTransform(ctm.inverse());
      // Keep vertices on the map bitmap (same clamp as edge-insert).
      const clampedX = Math.min(
        Math.max(loc.x, 0),
        mapWidth > 0 ? mapWidth : loc.x,
      );
      const clampedY = Math.min(
        Math.max(loc.y, 0),
        mapHeight > 0 ? mapHeight : loc.y,
      );
      const meters = pixelsToMeters(clampedX, clampedY, scale, sceneYMax);
      if (kind === "roi") {
        const roi = getRoiList().find((r) => r.uuid === uuid);
        if (!roi) {
          return;
        }
        const points = roi.points.map((p, i) =>
          i === index ? meters : p,
        ) as GeometryPoint[];
        replaceRoiPoints(uuid, points);
      } else {
        const trip = getTripwireList().find((t) => t.uuid === uuid);
        if (!trip) {
          return;
        }
        const points = trip.points.map((p, i) =>
          i === index ? meters : p,
        ) as GeometryPoint[];
        replaceTripPoints(uuid, points);
      }
    };
    const up = () => {
      window.removeEventListener("mousemove", move);
      window.removeEventListener("mouseup", up);
      // The click that ends a drag must not count as a pick or a delete.
      window.setTimeout(() => {
        vertexDragged.current = false;
      }, 10);
    };
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
  };

  const draftPx = useMemo(() => draft.map(toPx), [draft, toPx]);

  const areaRect = useMemo(() => {
    let a: [number, number] | null = null;
    let b: [number, number] | null = null;
    if (areaDrag) {
      [a, b] = [areaDrag.a, areaDrag.b];
    } else if (area.bounds) {
      a = toPx([area.bounds.minX, area.bounds.maxY]);
      b = toPx([area.bounds.maxX, area.bounds.minY]);
    }
    if (!a || !b) {
      return null;
    }
    return {
      x: Math.min(a[0], b[0]),
      y: Math.min(a[1], b[1]),
      width: Math.abs(a[0] - b[0]),
      height: Math.abs(a[1] - b[1]),
    };
  }, [areaDrag, area.bounds, toPx]);

  return (
    // Own hard-contract `#svgout` while active; Snap canvas is renamed to
    // `#svgout-snap` by SceneMapPane so lookups hit this visible map.
    <svg
      id="svgout"
      className={`ss-react-scene-map${mode !== "idle" ? ` is-${mode}` : ""}${area.armed ? " selecting-area" : ""}`}
      viewBox={paddedMapViewBox(mapWidth, mapHeight)}
      preserveAspectRatio="xMidYMid meet"
      width="100%"
      height="100%"
      onClick={onSvgClick}
      onMouseDown={onAreaDown}
      onMouseMove={onAreaMove}
      onMouseUp={onAreaUp}
    >
      <MapBitmap href={mapHref} width={mapWidth} height={mapHeight} />
      {rois.map((roi) => {
        const pts = roi.points.map(toPx);
        const pointsAttr = pts.map((p) => p.join(",")).join(" ");
        const labelAt = polyLabelPoint(pts);
        const editing = editingRoiUuid === roi.uuid;
        return (
          <g
            key={roi.uuid}
            id={`roi_${roi.uuid}`}
            className={`roi${
              isRoiGroupDeselected(roiGroupKey(roi.roi_type))
                ? " roi-hidden"
                : ""
            }${editing ? " is-editing" : ""}`}
          >
            <polygon
              points={pointsAttr}
              onClick={(ev) => onRoiClick(ev, roi)}
              onDoubleClick={(ev) => onRoiDoubleClick(ev, roi.uuid)}
              onContextMenu={(ev) => onRoiContextMenu(ev, roi.uuid)}
              className="ss-react-roi-poly is-group-fill"
              style={{
                stroke: roiGroupColor(roiGroupKey(roi.roi_type)),
                ["--roi-group-color" as string]: roiGroupColor(
                  roiGroupKey(roi.roi_type),
                ),
              }}
            />
            {roi.title && labelAt ? (
              <text
                className="ss-react-roi-title"
                x={labelAt[0]}
                y={labelAt[1]}
                pointerEvents="none"
              >
                {roi.title}
              </text>
            ) : null}
            {editing
              ? pts.map((p, i) => (
                  <circle
                    key={i}
                    className={`ss-react-vertex is-handle${
                      mergePicks.some(
                        (m) => m.uuid === roi.uuid && m.index === i,
                      )
                        ? " merge-vertex"
                        : ""
                    }`}
                    cx={p[0]}
                    cy={p[1]}
                    r={6}
                    onMouseDown={(ev) => dragVertex("roi", roi.uuid, i, ev)}
                    onClick={(ev) => {
                      if (ev.ctrlKey || ev.metaKey) {
                        ev.stopPropagation();
                        pickMergeVertex(roi.uuid, i);
                      }
                    }}
                    onContextMenu={(ev) => {
                      ev.preventDefault();
                      ev.stopPropagation();
                      deleteRoiVertex(roi, i);
                    }}
                  />
                ))
              : null}
          </g>
        );
      })}
      {trips.map((trip) => {
        const pts = trip.points.map(toPx);
        if (pts.length < 2) {
          return null;
        }
        const decor = tripDirectionDecor(pts[0], pts[1]);
        return (
          <g key={trip.uuid} id={`tripwire_${trip.uuid}`} className="tripwire">
            <line
              className="tripline ss-react-trip-line"
              x1={pts[0][0]}
              y1={pts[0][1]}
              x2={pts[1][0]}
              y2={pts[1][1]}
            />
            {decor ? (
              <g className="ss-react-trip-dir" pointerEvents="none">
                <line
                  className="ss-react-trip-arrow"
                  x1={decor.arrow.x1}
                  y1={decor.arrow.y1}
                  x2={decor.arrow.x2}
                  y2={decor.arrow.y2}
                />
                <polygon
                  className="ss-react-trip-arrowhead"
                  points={decor.head}
                />
              </g>
            ) : null}
            {trip.title ? (
              <text
                className="ss-react-trip-title"
                x={(pts[0][0] + pts[1][0]) / 2}
                y={(pts[0][1] + pts[1][1]) / 2 - 14}
                pointerEvents="none"
              >
                {trip.title}
              </text>
            ) : null}
            {pts.map((p, i) => (
              <circle
                key={i}
                className="ss-react-vertex"
                cx={p[0]}
                cy={p[1]}
                r={6}
                onMouseDown={(ev) => dragVertex("trip", trip.uuid, i, ev)}
              />
            ))}
          </g>
        );
      })}
      <SensorLayer sensors={sensors} scale={scale} sceneYMax={sceneYMax} />
      <ChildOverlaysLayer scale={scale} sceneYMax={sceneYMax} />
      <MarksLayer
        scale={scale}
        sceneYMax={sceneYMax}
        assetMarkColors={assetMarkColors}
      />
      {areaRect ? (
        <rect
          className="roi-selection-box"
          x={areaRect.x}
          y={areaRect.y}
          width={areaRect.width}
          height={areaRect.height}
          pointerEvents="none"
        />
      ) : null}
      {draftPx.length > 0 ? (
        <g className="ss-react-draft">
          {mode === "add-roi" && draftPx.length >= 3 ? (
            <polygon
              points={draftPx.map((p) => p.join(",")).join(" ")}
              className="ss-react-draft-poly"
            />
          ) : null}
          {mode === "add-roi" && draftPx.length === 2 ? (
            <polyline
              points={draftPx.map((p) => p.join(",")).join(" ")}
              className="ss-react-draft-line"
            />
          ) : null}
          {draftPx.map((p, i) => (
            <circle
              key={i}
              cx={p[0]}
              cy={p[1]}
              r={5}
              className="ss-react-draft-pt"
            />
          ))}
        </g>
      ) : null}
    </svg>
  );
});

declare global {
  interface Window {
    ssUseReactMap?: boolean;
  }
}
