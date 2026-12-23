// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { ToolId, ViewportEntityType } from "./types";

/** Phase 1.2 tool system: definitions for the viewport tool header. */
export interface ToolDef {
  id: ToolId;
  label: string;
  /** Bootstrap icon class (the app already ships bootstrap-icons). */
  icon: string;
  shortcut: string;
  hint: string;
  /** Tools sharing a group render as one flyout button on the rail. */
  group?: "analytics";
}

export const TOOLS: ToolDef[] = [
  {
    id: "live",
    label: "Live",
    icon: "bi-play-circle",
    shortcut: "L",
    hint: "Orbit (left-drag) and click to select (default). On a selected region: drag a point to move it, double-click an edge to add a point, Shift+click a point to remove it, Ctrl+click two points on each of two regions to merge them. On a selected tripwire: drag a point to stretch it, double-click an edge to add a point, Shift+click a point to remove it, Ctrl+click one end point on each of two tripwires to join them",
  },
  {
    id: "move",
    label: "Move",
    icon: "bi-arrows-move",
    shortcut: "W",
    hint: "Drag the gizmo to move the selection",
  },
  {
    id: "rotate",
    label: "Rotate",
    icon: "bi-arrow-clockwise",
    shortcut: "E",
    hint: "Drag the gizmo to rotate the selection",
  },
  {
    id: "scale",
    label: "Scale",
    icon: "bi-aspect-ratio",
    shortcut: "R",
    hint: "Drag the gizmo to scale the selection",
  },
  {
    id: "region",
    label: "Region",
    icon: "bi-bounding-box",
    shortcut: "G",
    hint: "Click floor points, double-click/Enter to finish (Esc cancels)",
    group: "analytics",
  },
  {
    id: "tripwire",
    label: "Tripwire",
    icon: "bi-slash",
    shortcut: "T",
    hint: "Click two floor points to place it (Esc cancels). Then double-click the line to add a middle point and drag points to reshape",
    group: "analytics",
  },
  {
    id: "camera",
    label: "Camera",
    icon: "bi-camera",
    shortcut: "C",
    hint: "Click the floor to place a camera marker",
  },
  {
    id: "sensor",
    label: "Sensor",
    icon: "bi-broadcast",
    shortcut: "S",
    hint: "Click the floor to place a sensor marker",
  },
  {
    id: "measure",
    label: "Measure",
    icon: "bi-rulers",
    shortcut: "M",
    hint: "Click start, drag to extend, click end · Esc clears",
  },
  {
    id: "select",
    label: "Select area",
    icon: "bi-crop",
    shortcut: "Q",
    hint: "Drag to select the regions, tripwires and GLB layers in an area (Esc clears). Click a selected layer's node to move it. On geospatial maps the area can also suggest OSM ROIs",
  },
];

export const ANALYTICS_TOOLS = TOOLS.filter((t) => t.group === "analytics");

/** Tools that attach the TransformControls gizmo to the selection. */
export const TRANSFORM_TOOLS: ToolId[] = ["move", "rotate", "scale"];

/** Tools with an in-progress floor-plane creation gesture. */
export const CREATION_TOOLS: ToolId[] = [
  "region",
  "tripwire",
  "camera",
  "sensor",
  "measure",
];

/** Entities the scale gizmo can edit (planar geometry + scene map GLB). */
export function entityCanScale(
  entity: { type: ViewportEntityType } | null | undefined,
): boolean {
  return (
    entity?.type === "region" ||
    entity?.type === "tripwire" ||
    entity?.type === "map"
  );
}

export function toolDef(id: ToolId): ToolDef {
  const def = TOOLS.find((t) => t.id === id);
  if (!def) {
    throw new Error(`unknown tool: ${id}`);
  }
  return def;
}
