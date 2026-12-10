// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/**
 * Floating Pipelines browser — same chrome as Open Cameras / Sensors so the
 * workspace Open menu does not navigate away from the 3D shell.
 */

import {
  useCallback,
  useRef,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import { createPortal } from "react-dom";
import { PipelinesApp } from "../pipelines/PipelinesApp";
import "./OpenSceneDialog.css";
import "./OpenAdminListDialog.css";

type Props = {
  open: boolean;
  authToken: string;
  isSuperuser: boolean;
  onClose: () => void;
};

export function OpenPipelinesDialog({
  open,
  authToken,
  isSuperuser,
  onClose,
}: Props) {
  const dialogRef = useRef<HTMLDivElement>(null);

  const onDialogKeyDown = useCallback(
    (ev: ReactKeyboardEvent) => {
      if (ev.key === "Escape") {
        ev.stopPropagation();
        onClose();
      }
    },
    [onClose],
  );

  if (typeof document === "undefined" || !open) {
    return null;
  }

  const node = (
    <div
      className="ss-open-scene-backdrop"
      onMouseDown={(ev) => {
        if (ev.target === ev.currentTarget) {
          onClose();
        }
      }}
    >
      <div
        ref={dialogRef}
        className="ss-open-scene-dialog ss-open-admin-dialog"
        role="dialog"
        aria-modal="true"
        aria-label="Pipelines"
        onKeyDown={onDialogKeyDown}
      >
        <div className="ss-open-scene-header">
          <h2 className="ss-open-scene-title">Pipelines</h2>
          <div className="ss-open-scene-header-actions">
            <button
              type="button"
              className="ss-open-scene-close"
              onClick={onClose}
              aria-label="Close"
            >
              ×
            </button>
          </div>
        </div>
        <div className="ss-open-admin-body" id="ss-pipelines-root">
          <PipelinesApp authToken={authToken} isSuperuser={isSuperuser} />
        </div>
      </div>
    </div>
  );

  return createPortal(node, document.body);
}
