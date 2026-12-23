// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useCallback, useEffect, useRef, useState } from "react";
import { useAppToast } from "../../components/ToastProvider";
import {
  frameToBase64,
  humanAutocalibMessage,
  pointsFromAutocalibResult,
  resolveAutocalibAvailability,
  startCameraAutocalibration,
  waitForCameraAutocalibration,
} from "../../lib/autocalibration";
import { api, type RestError } from "../../lib/rest";
import { useUiVariant } from "../../lib/uiVariants";
import { restPoseToRigEuler } from "../entities";
import { getViewportState } from "../store";
import {
  getCalibrateState,
  useCalibrateStore,
} from "./calibrateStore";
import {
  pairsToTransforms,
  TRANSFORM_TYPE_POINT,
  zipCalibratePairs,
} from "./types";
import {
  type CalibrateCameraOption,
  commitPriorPose,
  restorePriorPose,
  switchCalibrateCamera,
} from "./calibrateCamera";
import { CalibrateDetailsDialog } from "./CalibrateDetailsDialog";
import { fitChipModel } from "./fitPresentation";
import "./CalibrateWizard.css";

/** Below this bar width the step text is hidden (CSS class is-narrow). */
const NARROW_BAR_PX = 1100;

type Props = {
  sceneId: string;
  authToken: string;
  /** Camera choices for the `classic` variant's selector. */
  cameras: CalibrateCameraOption[];
};

/** ui-variant: calibrate (classic): camera, pose lock, origin and fx/fy inline. */
function ClassicControls({
  cameras,
  busy,
}: {
  cameras: CalibrateCameraOption[];
  busy: boolean;
}): React.JSX.Element {
  const cameraId = useCalibrateStore((s) => s.cameraId);
  const poseLocked = useCalibrateStore((s) => s.poseLocked);
  const poseOrigin = useCalibrateStore((s) => s.poseOrigin);
  const lockFocal = useCalibrateStore((s) => s.lockFocal);
  const setPoseLocked = useCalibrateStore((s) => s.setPoseLocked);
  const setLockFocal = useCalibrateStore((s) => s.setLockFocal);
  return (
    <>
      <label className="ss-cal-wizard-cam">
        <span className="ss-viewport-bar-label">Camera</span>
        <select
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
      </label>
      <label
        className="ss-cal-wizard-check"
        title="When locked, live MQTT extrinsics and optics are ignored and stored calibration is used"
      >
        <input
          type="checkbox"
          checked={poseLocked}
          disabled={busy}
          onChange={(ev) => {
            setPoseLocked(ev.target.checked);
            useCalibrateStore.setState({ dirty: true });
          }}
        />
        <span>Pose locked</span>
      </label>
      {poseOrigin ? (
        <span
          className="ss-cal-wizard-origin"
          title={`Calibration origin: ${poseOrigin}`}
        >
          Origin: {poseOrigin}
        </span>
      ) : null}
      {(["fx", "fy"] as const).map((axis) => (
        <label
          key={axis}
          className="ss-cal-wizard-check"
          title={
            lockFocal[axis]
              ? `Unlock ${axis} to estimate focal length (needs 6+ pairs)`
              : `Lock ${axis} when the focal length is known`
          }
        >
          <input
            type="checkbox"
            checked={lockFocal[axis]}
            disabled={busy}
            onChange={(ev) => {
              const checked = ev.target.checked;
              setLockFocal((prev) => ({ ...prev, [axis]: checked }));
              useCalibrateStore.setState({ dirty: true });
            }}
          />
          <span>Lock {axis}</span>
        </label>
      ))}
    </>
  );
}

/**
 * Tool-header wizard for Phase 2.3: camera context, pair count, undo/reset,
 * dirty-gated Save, and Exit.
 */
export function CalibrateWizard({
  sceneId,
  authToken,
  cameras,
}: Props): React.JSX.Element {
  const toast = useAppToast();
  const classic = useUiVariant("calibrate") === "classic";
  const cameraId = useCalibrateStore((s) => s.cameraId);
  const sensorId = useCalibrateStore((s) => s.sensorId);
  const cameraName = useCalibrateStore((s) => s.cameraName);
  const camPoints = useCalibrateStore((s) => s.camPoints);
  const mapPoints = useCalibrateStore((s) => s.mapPoints);
  const dirty = useCalibrateStore((s) => s.dirty);
  const optics = useCalibrateStore((s) => s.optics);
  const fit = useCalibrateStore((s) => s.fit);
  const poseLocked = useCalibrateStore((s) => s.poseLocked);
  const exit = useCalibrateStore((s) => s.exit);
  const undoPoint = useCalibrateStore((s) => s.undoPoint);
  const resetPoints = useCalibrateStore((s) => s.resetPoints);
  const markClean = useCalibrateStore((s) => s.markClean);
  const pairCount =
    camPoints.length === mapPoints.length ? camPoints.length : 0;
  const hasPoints = camPoints.length > 0 || mapPoints.length > 0;
  const [busy, setBusy] = useState(false);
  const [savedFlash, setSavedFlash] = useState(false);
  const [autoBusy, setAutoBusy] = useState(false);
  const [autoReady, setAutoReady] = useState(false);
  const [autoTitle, setAutoTitle] = useState(
    "Checking auto-calibration service…",
  );
  const feedImageUrl = useCalibrateStore((s) => s.feedImageUrl);
  const updatingPose = useCalibrateStore((s) => s.updatingPose);

  const canSave = pairCount >= 4 && dirty && !busy && Boolean(optics);
  const fitChip = fitChipModel(fit);
  const [detailsOpen, setDetailsOpen] = useState(false);
  const detailsBtnRef = useRef<HTMLButtonElement>(null);
  const barRef = useRef<HTMLDivElement>(null);
  const [narrowBar, setNarrowBar] = useState(false);
  const closeDetails = useCallback(() => {
    setDetailsOpen(false);
    detailsBtnRef.current?.focus();
  }, []);

  useEffect(() => {
    if (classic) {
      setDetailsOpen(false);
    }
  }, [classic]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const avail = await resolveAutocalibAvailability(sceneId, authToken);
      if (cancelled) {
        return;
      }
      setAutoReady(avail.ready);
      setAutoTitle(avail.title);
    })();
    return () => {
      cancelled = true;
    };
  }, [sceneId, sensorId, authToken]);

  const onExit = () => {
    if (dirty && !window.confirm("Discard unsaved calibration changes?")) {
      return;
    }
    restorePriorPose();
    exit();
  };

  const onAutoCalibrate = async () => {
    if (!sensorId || !optics || autoBusy) {
      return;
    }
    if (!feedImageUrl) {
      toast.show("Wait for a calibration frame first", "bad");
      return;
    }
    setAutoBusy(true);
    try {
      const image = await frameToBase64(feedImageUrl);
      const started = await startCameraAutocalibration(sensorId, image, [
        [optics.fx, 0, optics.cx],
        [0, optics.fy, optics.cy],
        [0, 0, 1],
      ]);
      if (started.status === "error") {
        toast.show(
          humanAutocalibMessage(started, "Auto calibrate failed"),
          "bad",
        );
        return;
      }
      toast.show("Detecting AprilTags…", "ok");
      const result = await waitForCameraAutocalibration(sensorId);
      if (result.status !== "success") {
        toast.show(
          humanAutocalibMessage(
            result,
            "Auto calibrate failed. Check that tags are visible in the frame.",
          ),
          "bad",
        );
        return;
      }
      const pts = pointsFromAutocalibResult(result);
      if (!pts) {
        toast.show("Auto calibrate returned no point correspondences", "bad");
        return;
      }
      getCalibrateState().replacePoints(pts.camPoints, pts.mapPoints);
      toast.show(
        `Auto calibrate found ${pts.camPoints.length} tag correspondences`,
        "ok",
      );
    } catch (err) {
      toast.show((err as Error).message || "Auto calibrate failed", "bad");
    } finally {
      setAutoBusy(false);
    }
  };

  const onSave = async () => {
    if (!canSave || !sensorId || !optics) {
      return;
    }
    setBusy(true);
    try {
      await api.updateCamera(authToken, sensorId, {
        name: optics.name || cameraName,
        sensor_id: sensorId,
        scene: sceneId,
        pose_locked: poseLocked,
        intrinsics: {
          fx: optics.fx,
          fy: optics.fy,
          cx: optics.cx,
          cy: optics.cy,
        },
        distortion: {
          k1: optics.k1,
          k2: optics.k2,
          p1: optics.p1,
          p2: optics.p2,
          k3: optics.k3,
        },
        resolution: { width: optics.width, height: optics.height },
        transform_type: TRANSFORM_TYPE_POINT,
        transforms: pairsToTransforms(
          zipCalibratePairs(camPoints, mapPoints),
        ),
      });
      toast.show("Camera calibration saved", "ok");
      markClean();
      setSavedFlash(true);
      window.setTimeout(() => setSavedFlash(false), 1500);
      // Refresh pose from server (authoritative). Skip identity — that is
      // the empty-transforms fallback (looks like Rx=180 after REST→rig).
      try {
        const row = (await api.getCamera(authToken, sensorId)) ?? {};
        const t = row.translation as number[] | undefined;
        const r = row.rotation as number[] | undefined;
        if (cameraId && Array.isArray(t) && t.length >= 3) {
          const restRot: [number, number, number] =
            Array.isArray(r) && r.length >= 3
              ? [Number(r[0]), Number(r[1]), Number(r[2])]
              : [0, 0, 0];
          const identity =
            Math.hypot(Number(t[0]), Number(t[1]), Number(t[2])) < 1e-9 &&
            Math.hypot(restRot[0], restRot[1], restRot[2]) < 1e-9;
          if (!identity) {
            getViewportState().updateEntity(cameraId, {
              position: [Number(t[0]), Number(t[1]), Number(t[2])],
              rotation: restPoseToRigEuler(restRot),
              restRotation: restRot,
              posed: true,
            });
          }
        }
      } catch {
        /* keep live preview pose */
      }
      // Saved pose is the new baseline; Exit / camera switch must not revert it.
      if (cameraId) {
        commitPriorPose(cameraId);
      }
    } catch (err) {
      toast.show((err as RestError).message || "Save failed", "bad");
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        onExit();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- exit once
  }, []);

  useEffect(() => {
    const bar = barRef.current;
    if (!bar) {
      return;
    }
    const ro = new ResizeObserver((entries) => {
      const entry = entries[0];
      if (entry) {
        setNarrowBar(entry.contentRect.width < NARROW_BAR_PX);
      }
    });
    ro.observe(bar);
    return () => ro.disconnect();
  }, []);

  const stepLabel = updatingPose
    ? pairCount >= 6
      ? "Updating pose + fx/fy…"
      : "Updating pose…"
    : pairCount < 4
      ? camPoints.length !== mapPoints.length
        ? `Step 2 · Pick points (cam ${camPoints.length} / map ${mapPoints.length})`
        : `Step 2 · Pick points (${pairCount}/4+)`
      : pairCount >= 6
        ? "Step 3–4 · Pose + fx/fy updated · Save when ready"
        : "Step 3–4 · Frustum updated · Save when ready";

  return (
    <div
      ref={barRef}
      className={`ss-cal-wizard ss-cal-wizard-calibrate${classic ? " is-classic" : narrowBar ? " is-narrow" : ""}`}
      role="toolbar"
      aria-label="Calibration wizard"
    >
      <div className="ss-cal-wizard-group ss-cal-wizard-group-start">
        <span className="ss-cal-wizard-badge">Calibrate</span>
        <span className="ss-cal-wizard-step" title={stepLabel}>
          {stepLabel}
        </span>
      </div>
      <span className="ss-viewport-bar-sep" aria-hidden="true" />
      {/* ui-variant: calibrate */}
      {classic ? (
        <div className="ss-cal-wizard-group">
          <ClassicControls cameras={cameras} busy={busy} />
        </div>
      ) : (
        <div className="ss-cal-wizard-group">
          <button
            type="button"
            ref={detailsBtnRef}
            className="ss-tool-btn"
            aria-haspopup="dialog"
            aria-expanded={detailsOpen}
            onClick={() => setDetailsOpen(true)}
            title="Open calibration details: fit, pose, and optics"
          >
            Details
          </button>
          {fitChip ? (
            <button
              type="button"
              className={`ss-cal-wizard-fit is-${fitChip.tone}${fitChip.dimmed ? " is-dimmed" : ""}`}
              aria-haspopup="dialog"
              aria-expanded={detailsOpen}
              onClick={() => setDetailsOpen(true)}
              title="Fit check: open calibration details"
            >
              {fitChip.text}
            </button>
          ) : null}
        </div>
      )}
      <span className="ss-viewport-bar-sep" aria-hidden="true" />
      <div className="ss-cal-wizard-group">
        <button
          type="button"
          className="ss-tool-btn"
          disabled={!hasPoints || busy}
          onClick={undoPoint}
          title="Undo last point"
        >
          Undo
        </button>
        <button
          type="button"
          className="ss-tool-btn"
          disabled={!hasPoints || busy}
          onClick={resetPoints}
          title="Clear all points"
        >
          Reset
        </button>
        <button
          type="button"
          className="ss-tool-btn"
          id="auto-autocalibration"
          disabled={!autoReady || autoBusy || !feedImageUrl || busy}
          title={autoBusy ? "Waiting for AprilTag calibration…" : autoTitle}
          onClick={() => void onAutoCalibrate()}
        >
          <i className="bi bi-lightning" aria-hidden="true" />
          <span className="ss-tool-label">
            {autoBusy ? "Calibrating…" : "Auto Calibrate"}
          </span>
        </button>
        <button
          type="button"
          className={`ss-tool-btn ss-tool-save${dirty && pairCount >= 4 ? " is-dirty" : ""}`}
          disabled={!canSave}
          onClick={onSave}
          title={
            camPoints.length !== mapPoints.length
              ? "Need an equal number of points in each view"
              : pairCount < 4
                ? "Need at least 4 point pairs"
                : "Save calibration (PUT camera)"
          }
        >
          <i className="bi bi-check-lg" aria-hidden="true" />
          <span className="ss-tool-label">
            {busy ? "Saving…" : savedFlash ? "Saved" : "Save"}
          </span>
        </button>
      </div>
      <span className="ss-viewport-bar-sep" aria-hidden="true" />
      <button
        type="button"
        className="ss-tool-btn ss-cal-wizard-exit"
        onClick={onExit}
        title="Exit calibrate (Esc)"
      >
        Exit
      </button>
      <CalibrateDetailsDialog
        open={detailsOpen && !classic}
        busy={busy}
        onClose={closeDetails}
      />
    </div>
  );
}
