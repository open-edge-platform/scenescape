// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { memo, useEffect, useSyncExternalStore } from "react";
import { metersToPixels } from "./coords";
import {
  bindChildOverlaysEvents,
  getChildOverlaysSnapshot,
  subscribeChildOverlays,
  type ChildSensorOverlay,
} from "./childOverlays";

type Props = {
  scale: number;
  sceneYMax: number;
};

function polyCenter(flat: number[]): [number, number] {
  let sx = 0;
  let sy = 0;
  const n = flat.length / 2;
  for (let i = 0; i < flat.length; i += 2) {
    sx += flat[i];
    sy += flat[i + 1];
  }
  return [sx / n, sy / n];
}

function sensorAnchor(
  x: number,
  y: number,
): { x: number; y: number; anchor: "start" | "end" } {
  return { x: x + 10, y: y - 10, anchor: "start" };
}

function sensorGeometry(
  sensor: ChildSensorOverlay,
  scale: number,
  sceneYMax: number,
): {
  cx: number;
  cy: number;
  area: "circle" | "poly" | null;
  circleR?: number;
  polyPoints?: string;
} | null {
  const area = sensor.area || "scene";
  if (area === "circle") {
    if (
      !Number.isFinite(Number(sensor.x)) ||
      !Number.isFinite(Number(sensor.y)) ||
      !Number.isFinite(Number(sensor.radius))
    ) {
      return null;
    }
    const [cx, cy] = metersToPixels(
      Number(sensor.x),
      Number(sensor.y),
      scale,
      sceneYMax,
    );
    return {
      cx,
      cy,
      area: "circle",
      circleR: Number(sensor.radius) * scale,
    };
  }
  if (area === "poly") {
    const flat: number[] = [];
    (sensor.points || []).forEach((m) => {
      const [px, py] = metersToPixels(Number(m[0]), Number(m[1]), scale, sceneYMax);
      flat.push(px, py);
    });
    if (flat.length < 6) {
      return null;
    }
    const [cx, cy] = polyCenter(flat);
    const polyPoints = flat
      .reduce<string[]>((acc, v, i) => {
        if (i % 2 === 0) {
          acc.push(`${v},${flat[i + 1]}`);
        }
        return acc;
      }, [])
      .join(" ");
    return { cx, cy, area: "poly", polyPoints };
  }
  // area === "scene": marker only (Selenium expects .sensor, no .area).
  if (Number.isFinite(Number(sensor.x)) && Number.isFinite(Number(sensor.y))) {
    const [cx, cy] = metersToPixels(
      Number(sensor.x),
      Number(sensor.y),
      scale,
      sceneYMax,
    );
    return { cx, cy, area: null };
  }
  return { cx: 0, cy: 0, area: null };
}

/**
 * Child-scene ROI / tripwire / sensor overlays on the React map.
 * Hard-contract ids: child_roi_*, child_tripwire_*, child_sensor_<title>.
 */
export const ChildOverlaysLayer = memo(function ChildOverlaysLayer({
  scale,
  sceneYMax,
}: Props) {
  useEffect(() => bindChildOverlaysEvents(), []);
  const data = useSyncExternalStore(
    subscribeChildOverlays,
    getChildOverlaysSnapshot,
    getChildOverlaysSnapshot,
  );

  return (
    <g className="ss-react-child-overlays" pointerEvents="none">
      {data.rois.map((roi) => {
        const pts = roi.points.map((m) =>
          metersToPixels(Number(m[0]), Number(m[1]), scale, sceneYMax),
        );
        if (pts.length < 3) {
          return null;
        }
        const flat = pts.flatMap((p) => p);
        const [cx, cy] = polyCenter(flat);
        const pointsAttr = pts.map((p) => p.join(",")).join(" ");
        return (
          <g
            key={roi.uuid}
            id={`child_roi_${roi.uuid}`}
            className="child_roi"
          >
            <polygon className="poly" points={pointsAttr} />
            <text id="name" x={cx} y={cy}>
              {roi.title || ""}
            </text>
            <text id="hierarchy" x={cx} y={cy + 15}>
              {roi.from_child_scene || ""}
            </text>
          </g>
        );
      })}
      {data.tripwires.map((trip) => {
        const pts = trip.points.map((m) =>
          metersToPixels(Number(m[0]), Number(m[1]), scale, sceneYMax),
        );
        if (pts.length < 2) {
          return null;
        }
        const midX = (pts[0][0] + pts[1][0]) / 2;
        const midY = (pts[0][1] + pts[1][1]) / 2;
        const label = [trip.from_child_scene, trip.title]
          .filter(Boolean)
          .join(" ")
          .trim();
        return (
          <g
            key={trip.uuid}
            id={`child_tripwire_${trip.uuid}`}
            className="child_tripwire"
          >
            <line
              className="tripline"
              x1={pts[0][0]}
              y1={pts[0][1]}
              x2={pts[1][0]}
              y2={pts[1][1]}
            />
            {label ? (
              <text x={midX} y={midY - 14}>
                {label}
              </text>
            ) : null}
          </g>
        );
      })}
      {data.sensors.map((sensor) => {
        const geom = sensorGeometry(sensor, scale, sceneYMax);
        if (!geom) {
          return null;
        }
        const namePos = sensorAnchor(geom.cx, geom.cy);
        return (
          <g
            key={sensor.title}
            id={`child_sensor_${sensor.title}`}
            className="area-group"
          >
            {geom.area === "circle" ? (
              <circle
                className="area"
                cx={geom.cx}
                cy={geom.cy}
                r={geom.circleR}
              />
            ) : null}
            {geom.area === "poly" && geom.polyPoints ? (
              <polygon className="area" points={geom.polyPoints} />
            ) : null}
            <circle className="sensor" cx={geom.cx} cy={geom.cy} r={7} />
            <text
              id="name"
              x={namePos.x}
              y={namePos.y}
              textAnchor={namePos.anchor}
            >
              {sensor.title}
            </text>
            <text id="hierarchy" x={geom.cx} y={geom.cy + 15}>
              {sensor.from_child_scene || ""}
            </text>
          </g>
        );
      })}
    </g>
  );
});
