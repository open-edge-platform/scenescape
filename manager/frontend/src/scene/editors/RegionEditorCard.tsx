// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useState } from "react";
import { OccupancyColorRange } from "../../components/OccupancyColorRange";
import { useAppToast } from "../../components/ToastProvider";
import { numberRois } from "../../lib/legacyBridge";
import { copyTextToClipboard } from "./copyText";
import type { RoiEntity } from "./types";

type Props = {
  roi: RoiEntity;
  index: number;
  isSuperuser: boolean;
  /** The ROI's type group is hidden on the map. */
  deselected?: boolean;
  onChange: (next: RoiEntity) => void;
  onRemove: (svgId: string) => void;
};

export function RegionEditorCard({
  roi,
  index,
  isSuperuser,
  deselected = false,
  onChange,
  onRemove,
}: Props) {
  const toast = useAppToast();
  const disabled = !isSuperuser || roi.readOnly;
  const [expanded, setExpanded] = useState(false);
  const detailsId = `roi-details-${roi.svgId}`;

  return (
    <div
      className={`form-roi${roi.osmDerived ? " proposed-roi" : ""}${deselected ? " roi-row-deselected" : ""}`}
      id={`form-${roi.svgId}`}
      ref={(el) => el?.setAttribute("for", roi.svgId)}
    >
      <div
        className={`ss-editor-row count-item col ss-editor-card${expanded ? " is-expanded" : ""}`}
      >
        <div className="ss-editor-row__primary">
          <div className="ss-editor-row__fields">
            <span className="ss-editor-row__index input-group-text roi-number">
              {index + 1}
            </span>
            <input
              type="text"
              className="form-control roi-title ss-editor-row__title"
              id={`input-${roi.svgId}`}
              aria-labelledby={`label-${roi.svgId}`}
              placeholder="ROI Name"
              required
              maxLength={100}
              disabled={disabled}
              value={roi.title}
              onChange={(e) => onChange({ ...roi, title: e.target.value })}
              onBlur={() => {
                numberRois();
              }}
            />
            {roi.osmDerived ? (
              <span
                className="osm-badge"
                title="This region was generated from OpenStreetMap data"
              >
                OSM
              </span>
            ) : null}
            <button
              type="button"
              className="ss-editor-row__toggle"
              aria-expanded={expanded}
              aria-controls={detailsId}
              title={expanded ? "Hide details" : "Show details"}
              onClick={() => setExpanded((v) => !v)}
            >
              <i
                className={`bi ${expanded ? "bi-chevron-up" : "bi-chevron-down"}`}
                aria-hidden="true"
              />
            </button>
          </div>
          {isSuperuser ? (
            <button
              className="ss-icon-btn ss-icon-btn--danger roi-remove ss-editor-row__remove"
              type="button"
              title="Remove this ROI"
              aria-label="Remove this ROI"
              onClick={(ev) => {
                ev.preventDefault();
                ev.stopPropagation();
                onRemove(roi.svgId);
              }}
            >
              <i className="bi bi-trash" aria-hidden="true" />
            </button>
          ) : null}
        </div>

        {expanded ? (
          <div className="ss-editor-row__details" id={detailsId}>
            {isSuperuser ? (
              <div className="ss-editor-geom">
                <div className="ss-editor-geom__row ss-editor-card-meta">
                  <div className="form-check form-check-inline ss-editor-geom__check">
                    <input
                      className="form-check-input roi-volumetric"
                      type="checkbox"
                      id={`volumetric-${roi.svgId}`}
                      checked={roi.volumetric}
                      onChange={(e) =>
                        onChange({ ...roi, volumetric: e.target.checked })
                      }
                    />
                    <label
                      className="form-check-label"
                      htmlFor={`volumetric-${roi.svgId}`}
                    >
                      Volumetric
                    </label>
                  </div>
                  <label className="ss-editor-inline-field">
                    <span>Height</span>
                    <input
                      type="number"
                      className="form-control roi-height"
                      value={roi.height}
                      min={0.1}
                      step={0.1}
                      onChange={(e) =>
                        onChange({
                          ...roi,
                          height: Number(e.target.value) || 1.0,
                        })
                      }
                    />
                  </label>
                  <label className="ss-editor-inline-field">
                    <span>Type</span>
                    <input
                      type="text"
                      className="form-control roi-type"
                      value={roi.roiType}
                      maxLength={150}
                      placeholder="e.g. cycleway"
                      onChange={(e) =>
                        onChange({ ...roi, roiType: e.target.value })
                      }
                    />
                  </label>
                  <label className="ss-editor-inline-field">
                    <span>Buffer</span>
                    <input
                      type="number"
                      className="form-control roi-buffer"
                      value={roi.buffer_size}
                      min={0}
                      step={0.1}
                      onChange={(e) =>
                        onChange({
                          ...roi,
                          buffer_size: Number(e.target.value) || 0,
                        })
                      }
                    />
                  </label>
                </div>
              </div>
            ) : null}

            <div className="roi-visualization ss-editor-sectors">
              <OccupancyColorRange
                value={{
                  greenMin: roi.greenMin,
                  yellowMin: roi.yellowMin,
                  redMin: roi.redMin,
                  rangeMax: roi.rangeMax,
                }}
                disabled={disabled}
                legacyInputClasses
                idPrefix={`roi-occ-${roi.svgId}`}
                onChange={(next) =>
                  onChange({
                    ...roi,
                    greenMin: next.greenMin,
                    yellowMin: next.yellowMin,
                    redMin: next.redMin,
                    rangeMax: next.rangeMax,
                  })
                }
              />
            </div>

            <div
              className="ss-editor-row__meta form-text text-muted roi-topic"
              id={`label-${roi.svgId}`}
            >
              <button
                type="button"
                className="ss-editor-copy-id topic-text"
                title="Click to copy the topic"
                onClick={() => void copyTextToClipboard(roi.topic, toast.show)}
              >
                {roi.topic}
              </button>
            </div>
          </div>
        ) : (
          <span id={`label-${roi.svgId}`} className="sr-only">
            {roi.title || "ROI"}
          </span>
        )}
      </div>
    </div>
  );
}
