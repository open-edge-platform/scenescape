// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import "./LoadingOverlay.css";

type Props = {
  label: string;
};

/**
 * Centered spinner + label over a `position: relative` parent. Swallows
 * pointer events so the covered canvas cannot be moved while it loads.
 */
export function LoadingOverlay({ label }: Props) {
  return (
    <div className="ss-loading-overlay" role="status" aria-live="polite">
      <span className="ss-loading-spinner" aria-hidden="true" />
      <span className="ss-loading-label">{label}</span>
    </div>
  );
}
