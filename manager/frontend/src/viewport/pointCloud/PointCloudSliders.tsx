// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import {
  MAX_POINT_CLOUD_SIZE,
  MIN_POINT_CLOUD_SIZE,
  getViewportState,
  pointCloudOpacityOf,
  pointCloudSizeOf,
  useViewportStore,
} from "../store";

type Props = {
  cameraId: string;
  /** Extra class on each slider label (e.g. properties-panel layout). */
  className?: string;
  /** Hide opacity while Project-all's shared override is in charge. */
  showOpacity?: boolean;
};

/** Per-camera point-cloud opacity and point-size sliders. */
export function PointCloudSliders({
  cameraId,
  className,
  showOpacity = true,
}: Props): React.JSX.Element {
  const opacity = useViewportStore((s) =>
    pointCloudOpacityOf(s.pointCloudOpacityById, cameraId),
  );
  const size = useViewportStore((s) =>
    pointCloudSizeOf(s.pointCloudSizeById, cameraId),
  );
  const cls = ["ss-cal-wizard-opacity", className].filter(Boolean).join(" ");
  const pct = Math.round(opacity * 100);
  const sizeCm = Math.round(size * 100);
  const stop = (ev: React.SyntheticEvent) => ev.stopPropagation();
  return (
    <>
      {showOpacity ? (
        <label
          className={cls}
          title="Point-cloud opacity for this sensor"
          onClick={stop}
          onPointerDown={stop}
        >
          <span className="ss-viewport-bar-label">Opacity</span>
          <input
            type="range"
            min={0}
            max={100}
            step={1}
            value={pct}
            onChange={(ev) =>
              getViewportState().setPointCloudOpacity(
                cameraId,
                Number(ev.target.value) / 100,
              )
            }
            aria-label="Point-cloud opacity"
          />
          <span className="ss-cal-wizard-opacity-val">{pct}%</span>
        </label>
      ) : null}
      <label
        className={cls}
        title="Point size in meters (scales with distance)"
        onClick={stop}
        onPointerDown={stop}
      >
        <span className="ss-viewport-bar-label">Size</span>
        <input
          type="range"
          min={Math.round(MIN_POINT_CLOUD_SIZE * 100)}
          max={Math.round(MAX_POINT_CLOUD_SIZE * 100)}
          step={1}
          value={sizeCm}
          onChange={(ev) =>
            getViewportState().setPointCloudSize(
              cameraId,
              Number(ev.target.value) / 100,
            )
          }
          aria-label="Point size"
        />
        <span className="ss-cal-wizard-opacity-val">
          {(sizeCm / 100).toFixed(2)} m
        </span>
      </label>
    </>
  );
}
