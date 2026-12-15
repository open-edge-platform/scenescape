// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useId, useRef } from "react";
import { createPortal } from "react-dom";
import { Button } from "../../components/Button";
import { FormSection } from "../../components/FormSection";
import "../../sheets/GeospatialMapPicker.css";
import { useCalibrateStore } from "./calibrateStore";
import { fitStatusLine } from "./fitPresentation";
import "./CalibrateDetailsDialog.css";

type Props = {
  open: boolean;
  busy: boolean;
  onClose: () => void;
};

const AXES = ["fx", "fy"] as const;

/** Keep Tab focus inside the dialog while it is open (aria-modal). */
function trapTab(ev: KeyboardEvent, root: HTMLElement | null): void {
  if (!root) {
    return;
  }
  const items = Array.from(
    root.querySelectorAll<HTMLElement>(
      "button:not([disabled]), input:not([disabled]), summary, [tabindex]:not([tabindex='-1'])",
    ),
  );
  if (items.length === 0) {
    return;
  }
  const first = items[0];
  const last = items[items.length - 1];
  const active = document.activeElement;
  if (ev.shiftKey && (active === first || active === root)) {
    ev.preventDefault();
    last.focus();
  } else if (!ev.shiftKey && active === last) {
    ev.preventDefault();
    first.focus();
  }
}

export function CalibrateDetailsDialog({ open, busy, onClose }: Props) {
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);
  const fit = useCalibrateStore((s) => s.fit);
  const camCount = useCalibrateStore((s) => s.camPoints.length);
  const mapCount = useCalibrateStore((s) => s.mapPoints.length);
  const poseLocked = useCalibrateStore((s) => s.poseLocked);
  const poseOrigin = useCalibrateStore((s) => s.poseOrigin);
  const lockFocal = useCalibrateStore((s) => s.lockFocal);
  const optics = useCalibrateStore((s) => s.optics);
  const setPoseLocked = useCalibrateStore((s) => s.setPoseLocked);
  const setLockFocal = useCalibrateStore((s) => s.setLockFocal);

  useEffect(() => {
    if (!open) {
      return;
    }
    dialogRef.current?.focus();
    // Capture phase: this runs before the window bubble-phase Escape handler
    // in CalibrateWizard, so Escape closes only this dialog.
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        ev.preventDefault();
        ev.stopPropagation();
        onClose();
        return;
      }
      if (ev.key === "Tab") {
        trapTab(ev, dialogRef.current);
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [open, onClose]);

  if (!open) {
    return null;
  }

  const line = fitStatusLine(fit, camCount, mapCount);
  const view = fit.view;
  const resolution =
    optics && optics.width > 0 && optics.height > 0
      ? `${optics.width} × ${optics.height}`
      : null;

  return createPortal(
    <div
      className="ss-geo-modal"
      role="presentation"
      onClick={onClose}
    >
      <div
        ref={dialogRef}
        className="ss-geo-modal-dialog ss-cal-details-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="ss-geo-modal-header">
          <h2 className="ss-geo-modal-title" id={titleId}>
            Calibration
          </h2>
          <div className="ss-geo-modal-actions">
            <Button variant="secondary" onClick={onClose}>
              Close
            </Button>
          </div>
        </div>
        <div className="ss-cal-details-body">
          <FormSection title="Fit" id="ss-cal-details-fit">
            <p
              className={`ss-cal-details-status is-${line.tone}`}
              role="status"
            >
              {line.text}
            </p>
            {view ? (
              <>
                <p className="ss-cal-details-summary">{view.summary}</p>
                {view.geometryWarnings.length > 0 ? (
                  <ul className="ss-cal-details-warnings">
                    {view.geometryWarnings.map((warning, index) => (
                      <li key={`${index}-${warning}`}>{warning}</li>
                    ))}
                  </ul>
                ) : null}
                <details className="ss-cal-details-points">
                  <summary>Point reprojection details</summary>
                  <ul className="ss-cal-details-rows">
                    {view.rows.map((row) => (
                      <li
                        key={row.label}
                        className={`ss-cal-details-row is-${row.state}`}
                      >
                        <span>{row.label}</span>
                        <span className="ss-cal-details-px">
                          {row.errorPx.toFixed(2)} px
                        </span>
                        <span>{row.stateText}</span>
                      </li>
                    ))}
                  </ul>
                </details>
              </>
            ) : null}
          </FormSection>

          <FormSection title="Pose and optics" id="ss-cal-details-pose">
            <div className="ss-cal-details-fields">
              <label
                className="ss-cal-details-check"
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
                <div className="ss-cal-details-fact">
                  <span className="ss-cal-details-fact-label">Origin</span>
                  <span>{poseOrigin}</span>
                </div>
              ) : null}
              {AXES.map((axis) => (
                <label
                  key={axis}
                  className="ss-cal-details-check"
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
              {resolution ? (
                <div className="ss-cal-details-fact">
                  <span className="ss-cal-details-fact-label">Resolution</span>
                  <span>{resolution}</span>
                </div>
              ) : null}
            </div>
          </FormSection>
        </div>
      </div>
    </div>,
    document.body,
  );
}
