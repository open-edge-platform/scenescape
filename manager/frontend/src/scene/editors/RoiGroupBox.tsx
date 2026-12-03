// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useState, type ReactNode } from "react";
import {
  UNCATEGORIZED_ROI_TYPE_LABEL,
  setRoiGroupColor,
  setRoiGroupSelected,
} from "./roiGroups";

type Props = {
  groupKey: string;
  color: string;
  selected: boolean;
  count: number;
  /** Rename the type of every ROI in the group. */
  onRename: (newKey: string) => void;
  children: ReactNode;
};

/** Collapsible box of ROI cards sharing one type, with map visibility and color. */
export function RoiGroupBox({
  groupKey,
  color,
  selected,
  count,
  onRename,
  children,
}: Props) {
  const [typeText, setTypeText] = useState(groupKey);
  useEffect(() => setTypeText(groupKey), [groupKey]);

  const commitRename = () => {
    const next = typeText.trim();
    if (next !== groupKey) {
      onRename(next);
    }
  };

  return (
    <div
      className="roi-group-box"
      data-group-key={groupKey}
      style={{ borderLeftColor: color }}
    >
      <div className="roi-group-header">
        <input
          type="checkbox"
          className="roi-group-toggle"
          checked={selected}
          title="Show/hide this group on the map. Hidden OSM suggestions are not saved; saved regions are kept."
          aria-label={`Show ${groupKey || UNCATEGORIZED_ROI_TYPE_LABEL} regions on the map`}
          onChange={(ev) => setRoiGroupSelected(groupKey, ev.target.checked)}
        />
        <input
          type="color"
          className="roi-group-color-input"
          value={color}
          title="Change this group's color"
          aria-label="Group color"
          onChange={(ev) => setRoiGroupColor(groupKey, ev.target.value)}
        />
        <input
          type="text"
          className="roi-group-type-input"
          maxLength={150}
          placeholder={UNCATEGORIZED_ROI_TYPE_LABEL}
          aria-label="Group type"
          value={typeText}
          onChange={(ev) => setTypeText(ev.target.value)}
          onBlur={commitRename}
          onKeyDown={(ev) => {
            if (ev.key === "Enter") {
              ev.currentTarget.blur();
            }
          }}
        />
        <span className="roi-group-count">({count})</span>
      </div>
      <div className="roi-group-body">{children}</div>
    </div>
  );
}
