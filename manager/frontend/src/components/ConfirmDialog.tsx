// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useId, useRef, type ReactNode } from "react";
import { createPortal } from "react-dom";
import "./Button.css";
import "./ConfirmDialog.css";

export type ConfirmDialogProps = {
  open: boolean;
  title: string;
  children: ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  danger?: boolean;
  busy?: boolean;
  /** Blocks the confirm action without implying work is in progress. */
  confirmDisabled?: boolean;
  /** Dismiss-only dialog: one action button, no cancel or header close. */
  alert?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
};

/** In-page confirm dialog (ViPPET-style) — replaces Django delete intermediate pages. */
export function ConfirmDialog({
  open,
  title,
  children,
  confirmLabel = "Delete",
  cancelLabel = "Cancel",
  danger = true,
  busy = false,
  confirmDisabled = false,
  alert = false,
  onConfirm,
  onCancel,
}: ConfirmDialogProps) {
  const titleId = useId();
  const cancelRef = useRef<HTMLButtonElement>(null);
  const confirmRef = useRef<HTMLButtonElement>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const busyRef = useRef(busy);
  busyRef.current = busy;
  const onCancelRef = useRef(onCancel);
  onCancelRef.current = onCancel;

  useEffect(() => {
    if (!open) {
      return;
    }
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    // Focus primary dismiss/confirm control when the dialog opens.
    (alert ? confirmRef : cancelRef).current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !busyRef.current) {
        onCancelRef.current();
        return;
      }
      if (e.key !== "Tab" || !dialogRef.current) {
        return;
      }
      const focusable = dialogRef.current.querySelectorAll<HTMLElement>(
        'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
      );
      if (!focusable.length) {
        return;
      }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => {
      document.body.style.overflow = prev;
      window.removeEventListener("keydown", onKey);
    };
  }, [open, alert]);

  if (!open) {
    return null;
  }

  return createPortal(
    <div className="ss-confirm" role="presentation" onClick={onCancel}>
      <div
        ref={dialogRef}
        className="ss-confirm-dialog"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby={titleId}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="ss-confirm-header">
          <h2 className="ss-confirm-title" id={titleId}>
            {title}
          </h2>
          {alert ? null : (
            <button
              type="button"
              className="ss-confirm-close"
              aria-label="Close"
              disabled={busy}
              onClick={onCancel}
            >
              ×
            </button>
          )}
        </div>
        <div className="ss-confirm-body">{children}</div>
        <div className="ss-confirm-footer">
          {alert ? null : (
            <button
              ref={cancelRef}
              type="button"
              className="ss-btn ss-btn--secondary"
              disabled={busy}
              onClick={onCancel}
            >
              {cancelLabel}
            </button>
          )}
          <button
            ref={confirmRef}
            type="button"
            className={`ss-btn ${danger ? "ss-btn--danger-solid" : "ss-btn--primary"}`}
            disabled={busy || confirmDisabled}
            onClick={onConfirm}
          >
            {busy ? "Working…" : confirmLabel}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
