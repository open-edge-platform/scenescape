// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type Dispatch,
  type ReactNode,
  type SetStateAction,
} from "react";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { useAppToast } from "../components/ToastProvider";
import { useChildStatusStore } from "../mqtt/childStatusStore";
import { glbApi } from "../lib/glbApi";
import { loadGlbLayers, useGlbLayerStore } from "../lib/glbLayers";
import { parseDeleteTarget, restDeleteTarget } from "../lib/restDelete";
import type { RestError } from "../lib/rest";
import type {
  SceneCameraBootstrap,
  SceneChildBootstrap,
  SceneSensorBootstrap,
} from "../scene/types";
import { enterCameraCalibrate } from "../viewport/calibrate";
import {
  removeRegionFromModel,
  removeTripwireFromModel,
} from "../viewport/geometrySync";
import { ProjectionOpacitySlider } from "../viewport/ProjectionOpacitySlider";
import {
  groupRegionsByType,
  regionGroupColor,
  regionTypeOf,
  ungroupedRegions,
} from "../viewport/regionTypeGroups";
import {
  groupTripwiresByType,
  tripwireGroupColor,
  tripwireTypeOf,
  ungroupedTripwires,
} from "../viewport/tripwireTypeGroups";
import { getViewportState, useViewportStore } from "../viewport/store";
import type {
  CameraEntity,
  ChildSceneEntity,
  GlbLayerEntity,
  RegionEntity,
  ToolId,
  TripwireEntity,
  ViewportEntity,
  ViewportEntityType,
} from "../viewport/types";
import { glbEntityId } from "../viewport/types";
import "../viewport/calibrate/CalibrateWizard.css";
import "./Outliner.css";

/** Scene-local create tools (same as the viewport toolbar). */
type OutlinerAddTool = Extract<
  ToolId,
  "region" | "tripwire" | "camera" | "sensor"
>;

const GROUPS: {
  type: ViewportEntityType;
  label: string;
  /** Activate the matching viewport creation tool (toolbar flow). */
  addTool?: OutlinerAddTool;
  /** Scene-agnostic sheet (gallery / link child). */
  addHref?: string;
  addLabel?: string;
  /** Scene-agnostic sheet (attach georeferenced scenes as children). */
  attachHref?: string;
  attachLabel?: string;
}[] = [
  { type: "map", label: "Scene map" },
  {
    type: "region",
    label: "Regions",
    addTool: "region",
    addLabel: "Add region",
  },
  {
    type: "tripwire",
    label: "Tripwires",
    addTool: "tripwire",
    addLabel: "Add tripwire",
  },
  {
    type: "camera",
    label: "Cameras",
    addTool: "camera",
    addLabel: "Add camera",
  },
  {
    type: "sensor",
    label: "Sensors",
    addTool: "sensor",
    addLabel: "Add sensor",
  },
  {
    type: "child",
    label: "Child scenes",
    addHref: "?ss=child-create",
    addLabel: "Link child",
    attachHref: "?ss=child-attach",
    attachLabel: "Attach georeferenced scenes",
  },
  { type: "mark", label: "Tracked objects" },
];

const TYPE_ICON: Record<ViewportEntityType, string> = {
  map: "bi-box",
  region: "bi-square",
  tripwire: "bi-slash",
  camera: "bi-camera-video",
  sensor: "bi-broadcast",
  mark: "bi-person-walking",
  child: "bi-diagram-2",
  glb: "bi-layers",
};

/** Icon color for entities whose color follows their type group. */
function groupIconStyle(entity: ViewportEntity): { color: string } | undefined {
  if (entity.type === "region") {
    return { color: regionGroupColor(entity.roiType) };
  }
  if (entity.type === "tripwire") {
    return { color: tripwireGroupColor(entity.tripwireType) };
  }
  return undefined;
}

/** Copy of a set with the key added or removed. */
function toggleKey(prev: Set<string>, key: string): Set<string> {
  const next = new Set(prev);
  if (next.has(key)) {
    next.delete(key);
  } else {
    next.add(key);
  }
  return next;
}

/** The set without the key; the same set when the key is absent. */
function revealKey(prev: Set<string>, key: string): Set<string> {
  if (!prev.has(key)) {
    return prev;
  }
  const next = new Set(prev);
  next.delete(key);
  return next;
}

/** Entity types shown in a group besides its own (GLB layers sit in Scene map). */
const GROUP_MEMBERS: Partial<Record<ViewportEntityType, ViewportEntityType[]>> =
  { map: ["map", "glb"] };

function groupOf(type: ViewportEntityType): ViewportEntityType {
  return type === "glb" ? "map" : type;
}

/** Sort rank inside a group: the scene map first, then GLB layers in stacking order. */
function rowRank(entity: ViewportEntity): number {
  return entity.type === "glb" ? 1 + entity.order : 0;
}

const COLLAPSED_KEY = "ss-outliner-collapsed";

type DeleteTarget = {
  id: string;
  name: string;
  type: ViewportEntityType;
  deleteUrl: string | null;
  isDraft: boolean;
};

function readCollapsed(): Set<ViewportEntityType> {
  try {
    const raw = sessionStorage.getItem(COLLAPSED_KEY);
    if (!raw) {
      return new Set();
    }
    const list = JSON.parse(raw) as unknown;
    if (!Array.isArray(list)) {
      return new Set();
    }
    return new Set(
      list.filter((t): t is ViewportEntityType => typeof t === "string"),
    );
  } catch {
    return new Set();
  }
}

function writeCollapsed(collapsed: Set<ViewportEntityType>): void {
  try {
    sessionStorage.setItem(COLLAPSED_KEY, JSON.stringify([...collapsed]));
  } catch {
    /* private mode / quota */
  }
}

function ChildStatusBadge({ entity }: { entity: ChildSceneEntity }) {
  const remoteId = entity.remoteChildId;
  const entry = useChildStatusStore((s) =>
    remoteId ? s.byRemoteId[remoteId] : undefined,
  );
  if (entity.childType !== "remote" || !remoteId) {
    return (
      <span
        className="ss-outliner-status ss-outliner-status--local"
        title="Local child"
      >
        local
      </span>
    );
  }
  const status = entry?.status || "unknown";
  const title =
    status === "error"
      ? entry?.message || "Error"
      : status === "connected"
        ? "Connected"
        : status === "disconnected"
          ? "Disconnected"
          : "Status unknown";
  return (
    <span
      className={`ss-outliner-status ss-outliner-status--${status}`}
      title={title}
      aria-label={title}
    />
  );
}

function resolveDeleteUrl(
  entity: ViewportEntity,
  cameras: SceneCameraBootstrap[],
  sensors: SceneSensorBootstrap[],
  children: SceneChildBootstrap[],
  isSuperuser: boolean,
): string | null {
  if (entity.type === "camera") {
    if (!isSuperuser) {
      return null;
    }
    return cameras.find((c) => c.id === entity.id)?.deleteUrl ?? null;
  }
  if (entity.type === "sensor") {
    if (!isSuperuser) {
      return null;
    }
    return sensors.find((s) => s.id === entity.id)?.deleteUrl ?? null;
  }
  if (entity.type === "child") {
    if (!isSuperuser) {
      return null;
    }
    return (
      entity.deleteUrl ||
      children.find(
        (c) =>
          c.id === entity.id ||
          c.restUid === entity.id ||
          c.restUid === entity.restUid,
      )?.deleteUrl ||
      null
    );
  }
  return null;
}

function canDeleteEntity(
  entity: ViewportEntity,
  cameras: SceneCameraBootstrap[],
  sensors: SceneSensorBootstrap[],
  children: SceneChildBootstrap[],
  isSuperuser: boolean,
): boolean {
  if (entity.type === "glb") {
    return isSuperuser;
  }
  if (entity.type === "mark" || entity.type === "map") {
    return false;
  }
  if (entity.type === "region" || entity.type === "tripwire") {
    return true;
  }
  if (entity.id.startsWith("draft-")) {
    return true;
  }
  return Boolean(
    resolveDeleteUrl(entity, cameras, sensors, children, isSuperuser),
  );
}

function OutlinerRow({
  entity,
  revealed,
  deletable,
  onDelete,
  cameraCard,
  isSuperuser,
  onTogglePlaced,
  placeBusy,
}: {
  entity: ViewportEntity;
  revealed: boolean;
  deletable: boolean;
  onDelete: (entity: ViewportEntity) => void;
  cameraCard?: SceneCameraBootstrap | null;
  isSuperuser?: boolean;
  onTogglePlaced?: (entity: GlbLayerEntity) => void;
  placeBusy?: boolean;
}) {
  const selected = useViewportStore((s) => s.selectedIds.includes(entity.id));
  const select = useViewportStore((s) => s.select);
  const updateEntity = useViewportStore((s) => s.updateEntity);
  const projecting = useViewportStore((s) =>
    entity.type === "camera" ? s.projectCameraIds.includes(entity.id) : false,
  );
  const cloudOn = useViewportStore((s) =>
    entity.type === "camera" ? s.pointCloudIds.includes(entity.id) : false,
  );
  const rowRef = useRef<HTMLDivElement>(null);
  const camera = entity.type === "camera" ? (entity as CameraEntity) : null;
  const posed = Boolean(camera?.posed);
  const pointCloud = Boolean(camera?.pointCloud);

  useEffect(() => {
    if (selected && revealed) {
      rowRef.current?.scrollIntoView({ block: "nearest" });
    }
  }, [selected, revealed]);

  return (
    <div
      ref={rowRef}
      role="option"
      aria-selected={selected}
      tabIndex={0}
      className={`ss-outliner-row${selected ? " is-selected" : ""}`}
      onClick={() => select(entity.id)}
      onKeyDown={(ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          select(entity.id);
        }
      }}
    >
      {entity.type === "glb" ? (
        <button
          type="button"
          className={`ss-outliner-eye ss-outliner-placed${entity.placed ? " is-on" : ""}`}
          disabled={placeBusy || !isSuperuser || !onTogglePlaced}
          title={
            entity.placed
              ? `Take ${entity.name} off the map`
              : `Place ${entity.name} on the map`
          }
          aria-label={
            entity.placed
              ? `Take ${entity.name} off the map`
              : `Place ${entity.name} on the map`
          }
          aria-pressed={entity.placed}
          onClick={(ev) => {
            ev.stopPropagation();
            onTogglePlaced?.(entity);
          }}
        >
          <i
            className={`bi ${entity.placed ? "bi-geo-alt-fill" : "bi-geo-alt"}`}
            aria-hidden="true"
          />
        </button>
      ) : (
        <button
          type="button"
          className="ss-outliner-eye"
          aria-label={
            entity.visible ? `Hide ${entity.name}` : `Show ${entity.name}`
          }
          aria-pressed={entity.visible}
          onClick={(ev) => {
            ev.stopPropagation();
            updateEntity(entity.id, { visible: !entity.visible });
          }}
        >
          <i
            className={`bi ${entity.visible ? "bi-eye" : "bi-eye-slash"}`}
            aria-hidden="true"
          />
        </button>
      )}
      <i
        className={`bi ${TYPE_ICON[entity.type]} ss-outliner-icon`}
        style={groupIconStyle(entity)}
        aria-hidden="true"
      />
      <span className="ss-outliner-name" title={entity.name}>
        {entity.name}
      </span>
      {entity.type === "mark" && (
        <span
          className="ss-outliner-dot"
          style={{ background: entity.color }}
          aria-hidden="true"
        />
      )}
      {entity.type === "child" && <ChildStatusBadge entity={entity} />}
      {entity.type === "child" && entity.editHref ? (
        <a
          className="ss-outliner-edit"
          href={entity.editHref}
          title={`Edit ${entity.name}`}
          aria-label={`Edit ${entity.name}`}
          onClick={(ev) => ev.stopPropagation()}
        >
          <i className="bi bi-pencil" aria-hidden="true" />
        </a>
      ) : null}
      {camera && pointCloud ? (
        <button
          type="button"
          className={`ss-outliner-row-action${cloudOn ? " is-on" : ""}`}
          title={cloudOn ? "Hide live point cloud" : "Show live point cloud"}
          aria-pressed={cloudOn}
          aria-label={`Point cloud ${entity.name}`}
          onClick={(ev) => {
            ev.stopPropagation();
            select(entity.id);
            getViewportState().setPointCloudEnabled(entity.id, !cloudOn);
          }}
        >
          <i
            className={`bi ${cloudOn ? "bi-cloud-fill" : "bi-cloud"}`}
            aria-hidden="true"
          />
        </button>
      ) : null}
      {camera && !pointCloud ? (
        <button
          type="button"
          className={`ss-outliner-row-action${projecting ? " is-on" : ""}`}
          disabled={!posed}
          title={
            posed
              ? projecting
                ? "Stop projecting onto the scene map"
                : "Project live frame onto the scene map"
              : "Calibrate this camera first — projection needs a pose"
          }
          aria-pressed={projecting}
          aria-label={`Project ${entity.name}`}
          onClick={(ev) => {
            ev.stopPropagation();
            select(entity.id);
            getViewportState().setProjectCameraEnabled(entity.id, !projecting);
          }}
        >
          <i className="bi bi-cast" aria-hidden="true" />
        </button>
      ) : null}
      {camera && isSuperuser && cameraCard ? (
        <button
          type="button"
          className="ss-outliner-row-action"
          title={`Calibrate ${entity.name}`}
          aria-label={`Calibrate ${entity.name}`}
          onClick={(ev) => {
            ev.stopPropagation();
            enterCameraCalibrate({
              cameraId: cameraCard.id,
              sensorId: cameraCard.sensorId,
              cameraName: cameraCard.name,
            });
          }}
        >
          <i className="bi bi-bullseye" aria-hidden="true" />
        </button>
      ) : null}
      {deletable ? (
        <button
          type="button"
          className="ss-outliner-delete"
          title={
            entity.type === "child"
              ? `Unlink ${entity.name}`
              : `Delete ${entity.name}`
          }
          aria-label={
            entity.type === "child"
              ? `Unlink ${entity.name}`
              : `Delete ${entity.name}`
          }
          onClick={(ev) => {
            ev.stopPropagation();
            onDelete(entity);
          }}
        >
          <i className="bi bi-trash" aria-hidden="true" />
        </button>
      ) : null}
    </div>
  );
}

/** Regions or tripwires of one type inside their group: collapsible, selectable, and shown or hidden as a set. */
function TypeSubgroup<T extends RegionEntity | TripwireEntity>({
  noun,
  typeKey,
  color,
  members,
  collapsed,
  onToggle,
  renderRow,
}: {
  noun: "region" | "tripwire";
  typeKey: string;
  color: string;
  members: T[];
  collapsed: boolean;
  onToggle: (key: string) => void;
  renderRow: (entity: T, revealed: boolean) => ReactNode;
}) {
  const bodyId = useId();
  const allVisible = members.every((m) => m.visible);
  const ids = members.map((m) => m.id);
  return (
    <div className="ss-outliner-subgroup">
      <div className="ss-outliner-subgroup-head">
        <button
          type="button"
          className="ss-outliner-subgroup-chevron"
          aria-expanded={!collapsed}
          aria-controls={bodyId}
          aria-label={`${collapsed ? "Expand" : "Collapse"} ${typeKey}`}
          onClick={() => onToggle(typeKey)}
        >
          <i
            className={`bi ${collapsed ? "bi-chevron-right" : "bi-chevron-down"}`}
            aria-hidden="true"
          />
        </button>
        <span
          className="ss-outliner-swatch"
          style={{ background: color }}
          title={`${typeKey} outline color`}
          aria-hidden="true"
        />
        <button
          type="button"
          className="ss-outliner-subgroup-name"
          title={`Select all ${typeKey} ${noun}s`}
          onClick={() => getViewportState().selectMany(ids)}
        >
          {typeKey}
        </button>
        <span className="ss-outliner-badge">{members.length}</span>
        <div className="ss-outliner-group-actions">
          <button
            type="button"
            className="ss-outliner-eye"
            aria-label={
              allVisible
                ? `Hide all ${typeKey} ${noun}s`
                : `Show all ${typeKey} ${noun}s`
            }
            aria-pressed={allVisible}
            onClick={() => {
              const store = getViewportState();
              for (const m of members) {
                store.updateEntity(m.id, { visible: !allVisible });
              }
            }}
          >
            <i
              className={`bi ${allVisible ? "bi-eye" : "bi-eye-slash"}`}
              aria-hidden="true"
            />
          </button>
        </div>
      </div>
      <div
        id={bodyId}
        className="ss-outliner-group-body"
        hidden={collapsed}
        role="group"
        aria-label={typeKey}
      >
        {members.map((m) => renderRow(m, !collapsed))}
      </div>
    </div>
  );
}

type AddMenuItem = {
  key: string;
  label: string;
  icon: string;
  onSelect?: () => void;
  href?: string;
};

/** `+` button that opens a short menu of things to add. */
function AddMenu({ label, items }: { label: string; items: AddMenuItem[] }) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) {
      return;
    }
    const onDown = (ev: MouseEvent) => {
      if (!wrapRef.current?.contains(ev.target as Node)) {
        setOpen(false);
      }
    };
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <div className="ss-outliner-menu-wrap" ref={wrapRef}>
      <button
        type="button"
        className="ss-outliner-add"
        title={label}
        aria-label={label}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={(ev) => {
          ev.stopPropagation();
          setOpen((v) => !v);
        }}
      >
        <i className="bi bi-plus" aria-hidden="true" />
      </button>
      {open ? (
        <div className="ss-outliner-menu" role="menu" aria-label={label}>
          {items.map((item) =>
            item.href ? (
              <a
                key={item.key}
                role="menuitem"
                className="ss-outliner-menu-item"
                href={item.href}
                onClick={() => setOpen(false)}
              >
                <i className={`bi ${item.icon}`} aria-hidden="true" />
                {item.label}
              </a>
            ) : (
              <button
                key={item.key}
                type="button"
                role="menuitem"
                className="ss-outliner-menu-item"
                onClick={() => {
                  setOpen(false);
                  item.onSelect?.();
                }}
              >
                <i className={`bi ${item.icon}`} aria-hidden="true" />
                {item.label}
              </button>
            ),
          )}
        </div>
      ) : null}
    </div>
  );
}

export type OutlinerProps = {
  isSuperuser?: boolean;
  authToken?: string;
  sceneId?: string;
  cameras?: SceneCameraBootstrap[];
  sensors?: SceneSensorBootstrap[];
  children?: SceneChildBootstrap[];
  onCamerasChange?: Dispatch<SetStateAction<SceneCameraBootstrap[]>>;
  onSensorsChange?: Dispatch<SetStateAction<SceneSensorBootstrap[]>>;
  onChildrenChange?: Dispatch<SetStateAction<SceneChildBootstrap[]>>;
  /** Show Preview control on the Cameras section (scene has cameras). */
  showPreviewToggle?: boolean;
  previewOpen?: boolean;
  onPreviewOpenChange?: (open: boolean) => void;
};

/**
 * Outliner: Blender-style entity tree. Groups mirror the spec entity list
 * (Regions → Tripwires → Cameras → Sensors → Tracked objects → Child scenes)
 * with badge counts and visibility eye toggles. Selection syncs both ways
 * through the viewport store (viewport click, strip click, outliner click).
 *
 * Cameras header: Preview, Project all, and +. Project-all Overlay (override)
 * appears under the header while Project-all is on; per-camera opacity lives
 * in Properties. Rows carry Project (Point cloud for lidar-like sensors) /
 * Calibrate / Delete.
 */
export function Outliner({
  isSuperuser = false,
  authToken = "",
  sceneId = "",
  cameras = [],
  sensors = [],
  children = [],
  onCamerasChange,
  onSensorsChange,
  onChildrenChange,
  showPreviewToggle = false,
  previewOpen = false,
  onPreviewOpenChange,
}: OutlinerProps) {
  const toast = useAppToast();
  const entities = useViewportStore((s) => s.entities);
  const projectAllActive = useViewportStore((s) => s.projectAllActive);
  const flatMapPresent = useViewportStore((s) => s.flatMapPresent);
  const mapStatus = useViewportStore((s) => s.mapStatus);
  const glbSupported = useGlbLayerStore((s) => s.supported);
  const glbMax = useGlbLayerStore((s) => s.maxLayers);
  const [glbBusy, setGlbBusy] = useState(false);
  const glbFileInput = useRef<HTMLInputElement | null>(null);
  const glbLayers = Object.values(entities)
    .filter((e): e is GlbLayerEntity => e.type === "glb")
    .sort((a, b) => a.order - b.order);
  const selectedType = useViewportStore((s) => {
    const id = s.selectedId;
    return id ? s.entities[id]?.type : undefined;
  });
  const posedCameraIds = cameras
    .map((c) => c.id)
    .filter((id) => {
      const e = entities[id];
      return e?.type === "camera" && e.posed;
    });
  const [collapsed, setCollapsed] =
    useState<Set<ViewportEntityType>>(readCollapsed);
  const [deleteTarget, setDeleteTarget] = useState<DeleteTarget | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [bulkDeleteIds, setBulkDeleteIds] = useState<string[] | null>(null);
  const [collapsedRegionTypes, setCollapsedRegionTypes] = useState<Set<string>>(
    new Set(),
  );
  const [collapsedTripwireTypes, setCollapsedTripwireTypes] = useState<
    Set<string>
  >(new Set());
  const selectedRegionType = useViewportStore((s) => {
    const sel = s.selectedId ? s.entities[s.selectedId] : undefined;
    return sel?.type === "region" ? regionTypeOf(sel.roiType) : null;
  });
  const selectedTripwireType = useViewportStore((s) => {
    const sel = s.selectedId ? s.entities[s.selectedId] : undefined;
    return sel?.type === "tripwire"
      ? tripwireTypeOf(sel.tripwireType) || null
      : null;
  });
  // Expand the type sub-group of the selected region or tripwire.
  useEffect(() => {
    if (!selectedRegionType) {
      return;
    }
    setCollapsedRegionTypes((prev) => revealKey(prev, selectedRegionType));
  }, [selectedRegionType]);
  useEffect(() => {
    if (!selectedTripwireType) {
      return;
    }
    setCollapsedTripwireTypes((prev) => revealKey(prev, selectedTripwireType));
  }, [selectedTripwireType]);
  const toggleRegionType = useCallback((key: string) => {
    setCollapsedRegionTypes((prev) => toggleKey(prev, key));
  }, []);
  const toggleTripwireType = useCallback((key: string) => {
    setCollapsedTripwireTypes((prev) => toggleKey(prev, key));
  }, []);

  useEffect(() => {
    if (!selectedType) {
      return;
    }
    const group = groupOf(selectedType);
    setCollapsed((prev) => {
      if (!prev.has(group)) {
        return prev;
      }
      const next = new Set(prev);
      next.delete(group);
      writeCollapsed(next);
      return next;
    });
  }, [selectedType]);

  const toggleGroup = useCallback((type: ViewportEntityType) => {
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(type)) {
        next.delete(type);
      } else {
        next.add(type);
      }
      writeCollapsed(next);
      return next;
    });
  }, []);

  const refreshGlbLayers = useCallback(async () => {
    await loadGlbLayers(authToken, sceneId);
    // A layer write rebuilt the stored map.
    getViewportState().reloadSceneMap();
  }, [authToken, sceneId]);

  /** Run one layer write, then reload the layers; failures surface as a toast. */
  const runGlb = async <T,>(
    action: () => Promise<T>,
    failure: string,
  ): Promise<T | undefined> => {
    setGlbBusy(true);
    try {
      const result = await action();
      await refreshGlbLayers();
      return result;
    } catch (err) {
      toast.show((err as RestError).message || failure, "bad");
      return undefined;
    } finally {
      setGlbBusy(false);
    }
  };

  const addGlbFile = async (file: File) => {
    const id = await runGlb(async () => {
      const preview = await glbApi.stagePreview(authToken, sceneId, file);
      const layer = await glbApi.createLayer(authToken, sceneId, {
        token: preview.token,
        anchor: preview.anchor,
        // Placing needs a flat base map under the layers.
        enabled: flatMapPresent,
      });
      return glbEntityId(layer.id);
    }, "Could not add GLB layer");
    if (id) {
      getViewportState().select(id);
      toast.show(`Added ${file.name}`, "ok");
    }
  };

  const togglePlaced = (layer: GlbLayerEntity) =>
    void runGlb(
      () =>
        glbApi.updateLayer(authToken, sceneId, layer.layerId, {
          enabled: !layer.placed,
        }),
      "Could not update GLB layer",
    );

  const requestDelete = useCallback(
    (entity: ViewportEntity) => {
      if (!canDeleteEntity(entity, cameras, sensors, children, isSuperuser)) {
        return;
      }
      setDeleteTarget({
        id: entity.id,
        name: entity.name,
        type: entity.type,
        deleteUrl: resolveDeleteUrl(
          entity,
          cameras,
          sensors,
          children,
          isSuperuser,
        ),
        isDraft: entity.id.startsWith("draft-"),
      });
    },
    [cameras, sensors, children, isSuperuser],
  );

  // Keyboard Delete / Backspace (from useViewportTools) and any other caller.
  useEffect(() => {
    const onRequest = (ev: Event) => {
      const ids = (ev as CustomEvent<{ ids?: string[] }>).detail?.ids ?? [];
      if (ids.length > 1) {
        setBulkDeleteIds(ids);
        return;
      }
      const id = ids[0];
      if (!id) {
        return;
      }
      const entity = getViewportState().entities[id];
      if (!entity) {
        return;
      }
      requestDelete(entity);
    };
    window.addEventListener("ss-request-entity-delete", onRequest);
    return () =>
      window.removeEventListener("ss-request-entity-delete", onRequest);
  }, [requestDelete]);

  const confirmDelete = useCallback(async () => {
    if (!deleteTarget) {
      return;
    }
    setDeleteBusy(true);
    try {
      const { id, type, deleteUrl, isDraft, name } = deleteTarget;
      if (type === "glb") {
        const layer = getViewportState().entities[id];
        if (!authToken || !sceneId || layer?.type !== "glb") {
          throw new Error("Authentication required to delete");
        }
        await glbApi.removeLayer(authToken, sceneId, layer.layerId);
        await refreshGlbLayers();
        toast.show(`Deleted ${name}`, "ok");
        setDeleteTarget(null);
        return;
      }
      if (
        (type === "camera" || type === "sensor" || type === "child") &&
        deleteUrl &&
        !isDraft
      ) {
        if (!authToken) {
          throw new Error("Authentication required to delete");
        }
        const target = parseDeleteTarget(deleteUrl);
        if (!target) {
          throw new Error("Unrecognized delete URL");
        }
        await restDeleteTarget(authToken, target);
        getViewportState().removeEntity(id);
        if (type === "camera") {
          onCamerasChange?.((prev) => prev.filter((c) => c.id !== id));
        } else if (type === "sensor") {
          onSensorsChange?.((prev) => prev.filter((s) => s.id !== id));
        } else {
          onChildrenChange?.((prev) =>
            prev.filter((c) => c.id !== id && c.restUid !== id),
          );
        }
        toast.show(
          type === "child" ? `Unlinked ${name}` : `Deleted ${name}`,
          "ok",
        );
        setDeleteTarget(null);
        if (type === "camera" || type === "sensor") {
          window.location.reload();
        }
        return;
      }

      getViewportState().commitHistory();
      if (type === "region") {
        removeRegionFromModel(id);
      } else if (type === "tripwire") {
        removeTripwireFromModel(id);
      }
      getViewportState().removeEntity(id);
      toast.show(
        type === "child" ? `Unlinked ${name}` : `Deleted ${name}`,
        "ok",
      );
      setDeleteTarget(null);
    } catch (err) {
      toast.show((err as RestError).message || "Delete failed", "bad");
      setDeleteBusy(false);
    } finally {
      setDeleteBusy(false);
    }
  }, [
    deleteTarget,
    authToken,
    sceneId,
    refreshGlbLayers,
    onCamerasChange,
    onSensorsChange,
    onChildrenChange,
    toast,
  ]);

  const confirmBulkDelete = useCallback(() => {
    if (!bulkDeleteIds) {
      return;
    }
    const store = getViewportState();
    const ids = bulkDeleteIds.filter(
      (id) => store.entities[id] && store.entities[id].type !== "glb",
    );
    store.commitHistory();
    for (const id of ids) {
      const type = store.entities[id].type;
      if (type === "region") {
        removeRegionFromModel(id);
      } else if (type === "tripwire") {
        removeTripwireFromModel(id);
      }
    }
    store.removeEntities(ids);
    // The box that picked these is spent once they are gone.
    store.clearAreaSelection();
    toast.show(
      `Deleted ${ids.length} ${ids.length === 1 ? "item" : "items"}`,
      "ok",
    );
    setBulkDeleteIds(null);
  }, [bulkDeleteIds, toast]);

  const deleteTitle =
    deleteTarget?.type === "child"
      ? "Unlink child scene?"
      : deleteTarget
        ? `Delete ${deleteTarget.type}?`
        : "Delete?";
  const deleteConfirmLabel =
    deleteTarget?.type === "child" ? "Unlink" : "Delete";

  return (
    <div className="ss-outliner" role="listbox" aria-label="Scene outliner">
      {GROUPS.map(
        ({
          type,
          label,
          addTool,
          addHref,
          addLabel,
          attachHref,
          attachLabel,
        }) => {
          const members = GROUP_MEMBERS[type] ?? [type];
          const items = Object.values(entities)
            .filter((e) => members.includes(e.type))
            .sort((a, b) => rowRank(a) - rowRank(b));
          const rows: ViewportEntity[] =
            type === "region"
              ? ungroupedRegions(items)
              : type === "tripwire"
                ? ungroupedTripwires(items)
                : items;
          const showSheetAdd = Boolean(isSuperuser && addHref);
          const showSheetAttach = Boolean(isSuperuser && attachHref);
          const showToolAdd = Boolean(addTool);
          const mapMenu: AddMenuItem[] = [];
          if (type === "map" && isSuperuser) {
            if (
              glbSupported &&
              authToken &&
              sceneId &&
              !glbBusy &&
              !(glbMax > 0 && glbLayers.length >= glbMax)
            ) {
              mapMenu.push({
                key: "glb",
                label: "Add GLB layer",
                icon: "bi-layers",
                onSelect: () => glbFileInput.current?.click(),
              });
            }
            if (!flatMapPresent && mapStatus !== "loading") {
              mapMenu.push({
                key: "flat",
                label: "Add flat map",
                icon: "bi-map",
                href: "?ss=scene-manage",
              });
            }
          }
          const showFlatRow = type === "map" && flatMapPresent;
          const count = items.length + (showFlatRow ? 1 : 0);
          if (
            count === 0 &&
            !showSheetAdd &&
            !showToolAdd &&
            mapMenu.length === 0
          ) {
            return null;
          }
          const isCollapsed = collapsed.has(type);
          const bodyId = `ss-outliner-body-${type}`;
          const renderGroupedRow = (e: ViewportEntity, revealed: boolean) => (
            <OutlinerRow
              key={e.id}
              entity={e}
              revealed={revealed && !isCollapsed}
              deletable={canDeleteEntity(
                e,
                cameras,
                sensors,
                children,
                isSuperuser,
              )}
              onDelete={requestDelete}
              isSuperuser={isSuperuser}
            />
          );
          return (
            <div
              key={type}
              className={`ss-outliner-group${isCollapsed ? " is-collapsed" : ""}`}
            >
              <div className="ss-outliner-group-header">
                <button
                  type="button"
                  className="ss-outliner-group-toggle"
                  aria-expanded={!isCollapsed}
                  aria-controls={bodyId}
                  onClick={() => toggleGroup(type)}
                  title={isCollapsed ? `Expand ${label}` : `Collapse ${label}`}
                >
                  <i
                    className={`bi ${isCollapsed ? "bi-chevron-right" : "bi-chevron-down"}`}
                    aria-hidden="true"
                  />
                  <span className="ss-outliner-group-label">{label}</span>
                  {type === "map" && glbBusy ? (
                    <span
                      className="ss-outliner-spinner"
                      role="status"
                      aria-label="Processing GLB"
                    />
                  ) : null}
                  <span className="ss-outliner-badge">{count}</span>
                </button>
                <div className="ss-outliner-group-actions">
                  {mapMenu.length > 0 ? (
                    <AddMenu label="Add to scene map" items={mapMenu} />
                  ) : null}
                  {type === "camera" &&
                  showPreviewToggle &&
                  onPreviewOpenChange ? (
                    <label
                      className={`ss-outliner-preview${previewOpen ? " is-on" : ""}`}
                      title={
                        previewOpen
                          ? "Hide live camera preview"
                          : "Show live camera preview in the dock"
                      }
                    >
                      <input
                        type="checkbox"
                        className="ss-outliner-preview-input"
                        checked={previewOpen}
                        onChange={(ev) =>
                          onPreviewOpenChange(ev.target.checked)
                        }
                        aria-label="Camera preview"
                      />
                      <i
                        className={`bi ${previewOpen ? "bi-camera-video-fill" : "bi-camera-video"}`}
                        aria-hidden="true"
                      />
                    </label>
                  ) : null}
                  {type === "camera" && items.length > 0 ? (
                    <button
                      type="button"
                      id="project-all-frames"
                      className={`ss-outliner-project-all${projectAllActive ? " is-on" : ""}`}
                      disabled={posedCameraIds.length === 0}
                      title={
                        posedCameraIds.length > 0
                          ? projectAllActive
                            ? "Stop projecting all cameras"
                            : "Project all calibrated cameras onto the scene map and show lidar point clouds"
                          : "Calibrate cameras first — projection needs a pose"
                      }
                      aria-label="Project all cameras"
                      aria-pressed={projectAllActive}
                      onClick={(ev) => {
                        ev.stopPropagation();
                        getViewportState().setProjectAllCameras(
                          !projectAllActive,
                        );
                      }}
                    >
                      <i className="bi bi-cast" aria-hidden="true" />
                    </button>
                  ) : null}
                  {showToolAdd && addTool ? (
                    <button
                      type="button"
                      className="ss-outliner-add"
                      title={addLabel}
                      aria-label={addLabel}
                      onClick={(ev) => {
                        ev.stopPropagation();
                        // Match the toolbar: expand the group and arm the tool.
                        setCollapsed((prev) => {
                          if (!prev.has(type)) {
                            return prev;
                          }
                          const next = new Set(prev);
                          next.delete(type);
                          writeCollapsed(next);
                          return next;
                        });
                        getViewportState().setTool(addTool);
                      }}
                    >
                      <i className="bi bi-plus" aria-hidden="true" />
                    </button>
                  ) : null}
                  {showSheetAdd && addHref ? (
                    <a
                      className="ss-outliner-add"
                      href={addHref}
                      title={addLabel}
                      aria-label={addLabel}
                      onClick={(ev) => ev.stopPropagation()}
                    >
                      <i className="bi bi-plus" aria-hidden="true" />
                    </a>
                  ) : null}
                  {showSheetAttach && attachHref ? (
                    <a
                      className="ss-outliner-add"
                      href={attachHref}
                      title={attachLabel}
                      aria-label={attachLabel}
                      onClick={(ev) => ev.stopPropagation()}
                    >
                      <i className="bi bi-link-45deg" aria-hidden="true" />
                    </a>
                  ) : null}
                </div>
              </div>
              {type === "camera" && projectAllActive ? (
                <div className="ss-outliner-overlay-bar">
                  <ProjectionOpacitySlider
                    className="ss-outliner-opacity"
                    projectAll
                  />
                </div>
              ) : null}
              <div
                id={bodyId}
                className="ss-outliner-group-body"
                hidden={isCollapsed}
                role="group"
                aria-label={label}
              >
                {type === "region"
                  ? groupRegionsByType(items).map(({ key, regions }) => (
                      <TypeSubgroup
                        key={key}
                        noun="region"
                        typeKey={key}
                        color={regionGroupColor(key)}
                        members={regions}
                        collapsed={collapsedRegionTypes.has(key)}
                        onToggle={toggleRegionType}
                        renderRow={renderGroupedRow}
                      />
                    ))
                  : null}
                {type === "tripwire"
                  ? groupTripwiresByType(items).map(({ key, tripwires }) => (
                      <TypeSubgroup
                        key={key}
                        noun="tripwire"
                        typeKey={key}
                        color={tripwireGroupColor(key)}
                        members={tripwires}
                        collapsed={collapsedTripwireTypes.has(key)}
                        onToggle={toggleTripwireType}
                        renderRow={renderGroupedRow}
                      />
                    ))
                  : null}
                {showFlatRow ? (
                  <div className="ss-outliner-row ss-outliner-row--static">
                    <span
                      className="ss-outliner-eye-spacer"
                      aria-hidden="true"
                    />
                    <i
                      className="bi bi-map ss-outliner-icon"
                      aria-hidden="true"
                    />
                    <span className="ss-outliner-name">Flat map</span>
                    {isSuperuser ? (
                      <a
                        className="ss-outliner-edit"
                        href="?ss=scene-manage"
                        title="Edit the flat map in scene settings"
                        aria-label="Edit flat map"
                      >
                        <i className="bi bi-pencil" aria-hidden="true" />
                      </a>
                    ) : null}
                  </div>
                ) : null}
                {rows.map((e) => (
                  <OutlinerRow
                    key={e.id}
                    entity={e}
                    revealed={!isCollapsed}
                    deletable={canDeleteEntity(
                      e,
                      cameras,
                      sensors,
                      children,
                      isSuperuser,
                    )}
                    onDelete={requestDelete}
                    cameraCard={
                      e.type === "camera"
                        ? (cameras.find((c) => c.id === e.id) ?? null)
                        : null
                    }
                    isSuperuser={isSuperuser}
                    onTogglePlaced={togglePlaced}
                    placeBusy={glbBusy}
                  />
                ))}
              </div>
            </div>
          );
        },
      )}
      <ConfirmDialog
        open={deleteTarget != null}
        title={deleteTitle}
        confirmLabel={deleteConfirmLabel}
        danger
        busy={deleteBusy}
        onConfirm={() => void confirmDelete()}
        onCancel={() => {
          if (!deleteBusy) {
            setDeleteTarget(null);
          }
        }}
      >
        {deleteTarget?.type === "child" ? (
          <p>
            Are you sure you want to unlink <strong>{deleteTarget.name}</strong>{" "}
            from this scene?
          </p>
        ) : (
          <>
            <p>
              Are you sure you want to delete{" "}
              <strong>{deleteTarget?.name}</strong>?
            </p>
            {deleteTarget &&
            (deleteTarget.type === "camera" ||
              deleteTarget.type === "sensor") &&
            !deleteTarget.isDraft ? (
              <p>This action cannot be undone.</p>
            ) : null}
          </>
        )}
      </ConfirmDialog>
      <ConfirmDialog
        open={bulkDeleteIds != null}
        title={`Delete ${bulkDeleteIds?.length ?? 0} items?`}
        confirmLabel="Delete"
        danger
        onConfirm={confirmBulkDelete}
        onCancel={() => setBulkDeleteIds(null)}
      >
        <p>
          Are you sure you want to delete the{" "}
          <strong>{bulkDeleteIds?.length ?? 0}</strong> selected regions and
          tripwires?
        </p>
      </ConfirmDialog>
      <input
        ref={glbFileInput}
        type="file"
        accept=".glb"
        hidden
        aria-label="GLB file"
        onChange={(ev) => {
          const file = ev.target.files?.[0];
          ev.target.value = "";
          if (file) {
            void addGlbFile(file);
          }
        }}
      />
    </div>
  );
}
