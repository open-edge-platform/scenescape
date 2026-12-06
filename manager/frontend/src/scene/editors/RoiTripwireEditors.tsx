// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { publishSceneTabCounts } from "../../lib/sceneTab";
import {
  numberRois,
  numberTripwires,
  syncRoiColorSectors,
} from "../../lib/legacyBridge";
import { createPortal } from "react-dom";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { RegionEditorCard } from "./RegionEditorCard";
import { RoiGroupBox } from "./RoiGroupBox";
import {
  getRoiGroupsVersion,
  isDroppedOnSave,
  isRoiGroupDeselected,
  renameRoiGroup,
  resolveRoiGroupColors,
  roiGroupKey,
  sortedGroupKeys,
  subscribeRoiGroups,
} from "./roiGroups";
import { TripwireEditorCard } from "./TripwireEditorCard";
import { persistSceneGeometry, type PersistIdMap } from "../../lib/roiPersist";
import { useAppToast } from "../../components/ToastProvider";
import { installSsMapFacade } from "../map/ssMap";
import {
  clearOsmDerivedFlags,
  removeRoi as modelRemoveRoi,
  removeTripwire as modelRemoveTrip,
  upsertRoiMeta,
  upsertTripMeta,
} from "../map/geometryModel";
import {
  roiFromLoad,
  tripwireFromLoad,
  type RoiEntity,
  type RoiLoadJson,
  type TripwireEntity,
  type TripwireLoadJson,
} from "./types";
import "./editors.css";

type Props = {
  sceneId: string;
  isSuperuser: boolean;
  authToken: string;
  initialRegions: RoiLoadJson[];
  initialTripwires: TripwireLoadJson[];
};

type PendingRemove =
  { kind: "roi"; svgId: string } | { kind: "trip"; svgId: string } | null;

function remapEntityIds<
  T extends { uuid: string; svgId: string; topic: string },
>(rows: T[], idMap: PersistIdMap, prefix: "roi" | "tripwire"): T[] {
  return rows.map((row) => {
    const nextId = idMap[row.uuid];
    if (!nextId || nextId === row.uuid) {
      return row;
    }
    return {
      ...row,
      uuid: nextId,
      svgId: `${prefix}_${nextId}`,
      topic: row.topic.split(row.uuid).join(nextId),
    };
  });
}

function publishDirty(kind: "roi" | "trip", dirty: boolean): void {
  const eventName = kind === "roi" ? "ss-roi-dirty" : "ss-trip-dirty";
  window.dispatchEvent(new CustomEvent(eventName, { detail: dirty }));
}

function pushRoiToModel(roi: RoiEntity, points?: number[][]): void {
  const sectors = [
    { color: "green", color_min: roi.greenMin },
    { color: "yellow", color_min: roi.yellowMin },
    { color: "red", color_min: roi.redMin },
  ];
  upsertRoiMeta(roi.uuid, {
    title: roi.title,
    volumetric: roi.volumetric,
    height: roi.height,
    buffer_size: roi.buffer_size,
    roi_type: roi.roiType,
    // Keep suggestion identity so deselected OSM previews stay skippable on save.
    osm_derived: Boolean(roi.osmDerived),
    range_max: roi.rangeMax,
    sectors,
    ...(points
      ? {
          points: points.map(
            (p) => [Number(p[0]), Number(p[1])] as [number, number],
          ),
        }
      : {}),
  });
  syncRoiColorSectors(roi.uuid, {
    thresholds: sectors,
    range_max: roi.rangeMax,
  });
}

/**
 * React ROI / tripwire field cards. Tracks dirty state for legacy Save buttons.
 * Metadata lives in the typed geometry model; map still owns pixel editing.
 */
export function RoiTripwireEditors({
  sceneId,
  isSuperuser,
  authToken,
  initialRegions,
  initialTripwires,
}: Props) {
  const toast = useAppToast();
  const [rois, setRois] = useState<RoiEntity[]>(() =>
    initialRegions
      .map((r) => roiFromLoad(r, sceneId))
      .filter((r): r is RoiEntity => Boolean(r)),
  );
  const [tripwires, setTripwires] = useState<TripwireEntity[]>(() =>
    initialTripwires
      .map((t) => tripwireFromLoad(t, sceneId))
      .filter((t): t is TripwireEntity => Boolean(t)),
  );
  const [roiDirty, setRoiDirty] = useState(false);
  const [tripDirty, setTripDirty] = useState(false);

  const roisRef = useRef(rois);
  const tripsRef = useRef(tripwires);
  const persistingRef = useRef(false);
  const toastRef = useRef(toast);
  const roiBaseRef = useRef("");
  const tripBaseRef = useRef("");
  const persistImplRef = useRef<
    (options?: { preferHidden?: boolean } | string[]) => Promise<void> | void
  >(() => undefined);
  toastRef.current = toast;
  roisRef.current = rois;
  tripsRef.current = tripwires;

  useEffect(() => {
    installSsMapFacade();
    initialRegions.forEach((raw) => {
      const uuid = String(raw.uuid || "").trim();
      if (!uuid) {
        return;
      }
      const entity = roiFromLoad(raw, sceneId);
      if (!entity) {
        return;
      }
      pushRoiToModel(entity, raw.points);
    });
    initialTripwires.forEach((raw) => {
      const uuid = String(raw.uuid || "").trim();
      if (!uuid) {
        return;
      }
      upsertTripMeta(uuid, {
        title: (raw.title || "").trim(),
        points: (raw.points || []).map(
          (p) => [Number(p[0]), Number(p[1])] as [number, number],
        ),
      });
    });
  }, [initialRegions, initialTripwires, sceneId]);

  useEffect(() => {
    persistImplRef.current = async (
      options?: { preferHidden?: boolean } | string[],
    ) => {
      if (persistingRef.current) {
        return;
      }
      persistingRef.current = true;
      const opts = options && !Array.isArray(options) ? options : undefined;
      if (opts?.preferHidden) {
        window.ssMap?.syncFromLegacyStringify?.();
      } else if (!window.ssUseReactMap) {
        window.ssMap?.stringifyRois();
        window.ssMap?.stringifyTripwires();
      } else {
        window.ssMap?.flushHidden();
      }
      try {
        const result = await persistSceneGeometry(authToken, sceneId, opts);
        // Deselected unsaved OSM suggestions were skipped by persist; drop them
        // instead of clearing osmDerived (which would recreate them on next save).
        setRois((prev) => {
          const next: typeof prev = [];
          for (const r of remapEntityIds(prev, result.roiIds, "roi")) {
            if (
              r.osmDerived &&
              isDroppedOnSave({
                roi_type: r.roiType,
                osm_derived: true,
              })
            ) {
              modelRemoveRoi(r.uuid);
              continue;
            }
            next.push(r.osmDerived ? { ...r, osmDerived: false } : r);
          }
          return next;
        });
        clearOsmDerivedFlags();
        setTripwires((prev) =>
          remapEntityIds(prev, result.tripIds, "tripwire"),
        );
        roiBaseRef.current =
          (document.getElementById("id_rois") as HTMLInputElement | null)
            ?.value ?? roiBaseRef.current;
        tripBaseRef.current =
          (document.getElementById("tripwires") as HTMLInputElement | null)
            ?.value ?? tripBaseRef.current;
        publishDirty("roi", false);
        publishDirty("trip", false);
        setRoiDirty(false);
        setTripDirty(false);
        toastRef.current.show("Regions saved", "ok");
      } catch (err) {
        const message =
          err && typeof err === "object" && "message" in err
            ? String((err as { message?: unknown }).message || "Save failed")
            : "Save failed";
        toastRef.current.show(message, "bad");
        throw err;
      } finally {
        persistingRef.current = false;
      }
    };
  }, [authToken, sceneId]);

  useEffect(() => {
    const persist = (options?: { preferHidden?: boolean } | string[]) =>
      persistImplRef.current(options);
    window.ssPersistGeometry = persist;
    return () => {
      if (window.ssPersistGeometry === persist) {
        delete window.ssPersistGeometry;
      }
    };
  }, []);

  useEffect(() => {
    publishDirty("roi", roiDirty);
  }, [roiDirty]);

  useEffect(() => {
    publishDirty("trip", tripDirty);
  }, [tripDirty]);

  useEffect(() => {
    /* Baseline hidden JSON after legacy map init; then watch for geometry edits. */
    const roiInput = document.getElementById(
      "id_rois",
    ) as HTMLInputElement | null;
    const tripInput = document.getElementById(
      "tripwires",
    ) as HTMLInputElement | null;
    roiBaseRef.current = roiInput?.value ?? "";
    tripBaseRef.current = tripInput?.value ?? "";
    const arm = window.setTimeout(() => {
      roiBaseRef.current = roiInput?.value ?? "";
      tripBaseRef.current = tripInput?.value ?? "";
      window.ssMap?.syncFromLegacyStringify();
    }, 1200);
    const onGeom = (ev: Event) => {
      const kind = (ev as CustomEvent<{ kind?: string }>).detail?.kind;
      if (kind === "trips") {
        setTripDirty(true);
        return;
      }
      if (kind === "rois") {
        setRoiDirty(true);
        return;
      }
      setRoiDirty(true);
      setTripDirty(true);
    };
    window.addEventListener("ss-geometry-stringified", onGeom);
    const poll = window.setInterval(() => {
      if (roiInput && roiInput.value !== roiBaseRef.current) {
        setRoiDirty(true);
      }
      if (tripInput && tripInput.value !== tripBaseRef.current) {
        setTripDirty(true);
      }
    }, 600);
    return () => {
      window.clearTimeout(arm);
      window.clearInterval(poll);
      window.removeEventListener("ss-geometry-stringified", onGeom);
    };
  }, []);

  useEffect(() => {
    const addRoi = (
      payload: Partial<RoiEntity> & { svgId: string; uuid: string },
    ) => {
      setRois((prev) => {
        if (prev.some((r) => r.svgId === payload.svgId)) {
          return prev;
        }
        return [
          ...prev,
          {
            svgId: payload.svgId,
            uuid: payload.uuid,
            title: payload.title || "",
            volumetric: payload.volumetric ?? false,
            height: payload.height ?? 1.0,
            buffer_size: payload.buffer_size ?? 0.0,
            roiType: payload.roiType ?? "",
            osmDerived: payload.osmDerived ?? false,
            greenMin: payload.greenMin ?? 0,
            yellowMin: payload.yellowMin ?? 2,
            redMin: payload.redMin ?? 5,
            rangeMax: payload.rangeMax ?? 10,
            topic:
              payload.topic ||
              `scenescape/event/region/${sceneId}/${payload.uuid}/count`,
          },
        ];
      });
      setRoiDirty(true);
      window.requestAnimationFrame(() => {
        numberRois();
      });
    };

    const addTripwire = (
      payload: Partial<TripwireEntity> & { svgId: string; uuid: string },
    ) => {
      setTripwires((prev) => {
        if (prev.some((t) => t.svgId === payload.svgId)) {
          return prev;
        }
        return [
          ...prev,
          {
            svgId: payload.svgId,
            uuid: payload.uuid,
            title: payload.title || "",
            topic:
              payload.topic ||
              `scenescape/event/tripwire/${sceneId}/${payload.uuid}/objects`,
          },
        ];
      });
      setTripDirty(true);
      window.requestAnimationFrame(() => {
        numberTripwires();
      });
    };

    window.ssRoiEditors = {
      addRoi,
      addTripwire,
      hasRoi: (svgId: string) => roisRef.current.some((r) => r.svgId === svgId),
      hasTripwire: (svgId: string) =>
        tripsRef.current.some((t) => t.svgId === svgId),
    };

    const onRoiAdd = (ev: Event) => {
      const detail = (ev as CustomEvent<Parameters<typeof addRoi>[0]>).detail;
      if (detail?.svgId) {
        addRoi(detail);
      }
    };
    const onTripAdd = (ev: Event) => {
      const detail = (ev as CustomEvent<Parameters<typeof addTripwire>[0]>)
        .detail;
      if (detail?.svgId) {
        addTripwire(detail);
      }
    };
    // Map gestures: ask to delete a region (confirmed), or drop one that a merge absorbed.
    const onRoiRemoveRequest = (ev: Event) => {
      const uuid = (ev as CustomEvent<{ uuid?: string }>).detail?.uuid;
      if (uuid) {
        setPendingRemove({ kind: "roi", svgId: `roi_${uuid}` });
      }
    };
    const onRoiRowDrop = (ev: Event) => {
      const uuid = (ev as CustomEvent<{ uuid?: string }>).detail?.uuid;
      if (!uuid) {
        return;
      }
      modelRemoveRoi(uuid);
      setRois((prev) => prev.filter((r) => r.svgId !== `roi_${uuid}`));
      setRoiDirty(true);
    };
    window.addEventListener("ss-roi-form-add", onRoiAdd);
    window.addEventListener("ss-tripwire-form-add", onTripAdd);
    window.addEventListener("ss-roi-remove-request", onRoiRemoveRequest);
    window.addEventListener("ss-roi-row-drop", onRoiRowDrop);

    return () => {
      window.removeEventListener("ss-roi-form-add", onRoiAdd);
      window.removeEventListener("ss-tripwire-form-add", onTripAdd);
      window.removeEventListener("ss-roi-remove-request", onRoiRemoveRequest);
      window.removeEventListener("ss-roi-row-drop", onRoiRowDrop);
      delete window.ssRoiEditors;
    };
  }, [sceneId]);

  useEffect(() => {
    publishSceneTabCounts({
      regions: rois.length,
      tripwires: tripwires.length,
    });
  }, [rois.length, tripwires.length]);

  useEffect(() => {
    const noRegions = document.getElementById("no-regions");
    if (noRegions) {
      noRegions.style.display = rois.length ? "none" : "";
    }
  }, [rois.length]);

  useEffect(() => {
    const noTrips = document.getElementById("no-tripwires");
    if (noTrips) {
      noTrips.style.display = tripwires.length ? "none" : "";
    }
  }, [tripwires.length]);

  useEffect(() => {
    const empty = document.getElementById("no-regions");
    if (!empty) {
      return;
    }
    empty.hidden = rois.length > 0;
    if (rois.length === 0) {
      empty.innerHTML = "";
      const p = document.createElement("p");
      p.textContent = "No regions of interest defined.";
      empty.appendChild(p);
      if (isSuperuser) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn btn-primary btn-sm";
        btn.id = "empty-new-roi";
        btn.textContent = "+ New Region";
        empty.appendChild(btn);
      }
    }
  }, [rois.length, isSuperuser]);

  useEffect(() => {
    const empty = document.getElementById("no-tripwires");
    if (!empty) {
      return;
    }
    empty.hidden = tripwires.length > 0;
    if (tripwires.length === 0) {
      empty.innerHTML = "";
      const p = document.createElement("p");
      p.textContent = "No tripwires defined.";
      empty.appendChild(p);
      if (isSuperuser) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn btn-primary btn-sm";
        btn.id = "empty-new-tripwire";
        btn.textContent = "+ New Tripwire";
        empty.appendChild(btn);
      }
    }
  }, [tripwires.length, isSuperuser]);

  const [pendingRemove, setPendingRemove] = useState<PendingRemove>(null);
  const [removeBusy, setRemoveBusy] = useState(false);

  const requestRemoveRoi = (svgId: string) => {
    setPendingRemove({ kind: "roi", svgId });
  };

  const requestRemoveTripwire = (svgId: string) => {
    setPendingRemove({ kind: "trip", svgId });
  };

  const confirmPendingRemove = async () => {
    if (!pendingRemove) {
      return;
    }
    setRemoveBusy(true);
    try {
      if (pendingRemove.kind === "roi") {
        const uuid = pendingRemove.svgId.replace(/^roi_/, "");
        modelRemoveRoi(uuid);
        setRois((prev) => prev.filter((r) => r.svgId !== pendingRemove.svgId));
        window.ssMap?.flushHidden();
        try {
          await persistImplRef.current();
        } catch {
          setRoiDirty(true);
        }
      } else {
        const uuid = pendingRemove.svgId.replace(/^tripwire_/, "");
        modelRemoveTrip(uuid);
        setTripwires((prev) =>
          prev.filter((t) => t.svgId !== pendingRemove.svgId),
        );
        window.ssMap?.flushHidden();
        try {
          await persistImplRef.current();
        } catch {
          setTripDirty(true);
        }
      }
      setPendingRemove(null);
    } finally {
      setRemoveBusy(false);
    }
  };

  const [roiHost, setRoiHost] = useState<HTMLElement | null>(null);
  const [tripHost, setTripHost] = useState<HTMLElement | null>(null);
  useLayoutEffect(() => {
    const sync = () => {
      setRoiHost(document.getElementById("roi-fields"));
      setTripHost(document.getElementById("tripwire-fields"));
    };
    sync();
    const frame = window.requestAnimationFrame(sync);
    return () => window.cancelAnimationFrame(frame);
  }, []);

  useSyncExternalStore(subscribeRoiGroups, getRoiGroupsVersion);
  const groupedRois = new Map<string, RoiEntity[]>();
  rois.forEach((roi) => {
    const key = roiGroupKey(roi.roiType);
    groupedRois.set(key, [...(groupedRois.get(key) ?? []), roi]);
  });
  const groupKeys = sortedGroupKeys(groupedRois.keys());
  const groupColors = resolveRoiGroupColors(groupKeys);

  const renameGroupType = (oldKey: string, newKey: string) => {
    renameRoiGroup(oldKey, newKey);
    setRoiDirty(true);
    setRois((prev) =>
      prev.map((r) => {
        if (roiGroupKey(r.roiType) !== oldKey) {
          return r;
        }
        const next = { ...r, roiType: newKey };
        pushRoiToModel(next);
        return next;
      }),
    );
  };

  const renderRoiCard = (roi: RoiEntity) => (
    <RegionEditorCard
      key={roi.svgId}
      roi={roi}
      index={rois.indexOf(roi)}
      isSuperuser={isSuperuser}
      deselected={isRoiGroupDeselected(roiGroupKey(roi.roiType))}
      onChange={(next) => {
        setRoiDirty(true);
        pushRoiToModel(next);
        setRois((prev) => prev.map((r) => (r.svgId === next.svgId ? next : r)));
      }}
      onRemove={requestRemoveRoi}
    />
  );

  return (
    <>
      {roiHost
        ? createPortal(
            <>
              {isSuperuser
                ? groupKeys.map((key) => (
                    <RoiGroupBox
                      key={key}
                      groupKey={key}
                      color={groupColors.get(key) ?? "#cccccc"}
                      selected={!isRoiGroupDeselected(key)}
                      count={groupedRois.get(key)?.length ?? 0}
                      onRename={(next) => renameGroupType(key, next)}
                    >
                      {(groupedRois.get(key) ?? []).map(renderRoiCard)}
                    </RoiGroupBox>
                  ))
                : rois.map(renderRoiCard)}
            </>,
            roiHost,
          )
        : null}
      {tripHost
        ? createPortal(
            <>
              {tripwires.map((trip, index) => (
                <TripwireEditorCard
                  key={trip.svgId}
                  tripwire={trip}
                  index={index}
                  isSuperuser={isSuperuser}
                  onChange={(next) => {
                    setTripDirty(true);
                    upsertTripMeta(next.uuid, { title: next.title });
                    setTripwires((prev) =>
                      prev.map((t) => (t.svgId === next.svgId ? next : t)),
                    );
                  }}
                  onRemove={requestRemoveTripwire}
                />
              ))}
            </>,
            tripHost,
          )
        : null}
      <ConfirmDialog
        open={pendingRemove !== null}
        title={
          pendingRemove?.kind === "trip" ? "Remove tripwire?" : "Remove region?"
        }
        confirmLabel="Remove"
        danger
        busy={removeBusy}
        onCancel={() => {
          if (!removeBusy) {
            setPendingRemove(null);
          }
        }}
        onConfirm={() => void confirmPendingRemove()}
      >
        {pendingRemove?.kind === "trip"
          ? "Are you sure you wish to remove this tripwire?"
          : "Are you sure you wish to remove this ROI?"}
      </ConfirmDialog>
    </>
  );
}
