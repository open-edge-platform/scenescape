// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { KeyboardEvent, PointerEvent } from "react";
import { headingFromOffset, normalizeHeading } from "../lib/glbAlignment";
import "./GlbLayersSection.css";

type Props = {
  label: string;
  value: number;
  onChange: (heading: number) => void;
  disabled?: boolean;
};

/** Heading dial: drag to point, or use arrow keys (Shift for 15 degree steps). */
export function GlbHeadingDial({ label, value, onChange, disabled = false }: Props) {
  const angle = normalizeHeading(value);

  const pick = (e: PointerEvent<SVGSVGElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    const dx = e.clientX - (box.left + box.width / 2);
    const dy = e.clientY - (box.top + box.height / 2);
    onChange(Math.round(headingFromOffset(dx, dy)));
  };

  const onKeyDown = (e: KeyboardEvent<SVGSVGElement>) => {
    const step = e.shiftKey ? 15 : 1;
    if (e.key === "ArrowRight" || e.key === "ArrowUp") {
      e.preventDefault();
      onChange(normalizeHeading(angle + step));
    } else if (e.key === "ArrowLeft" || e.key === "ArrowDown") {
      e.preventDefault();
      onChange(normalizeHeading(angle - step));
    }
  };

  return (
    <svg
      className="glb-dial"
      viewBox="-50 -50 100 100"
      role="slider"
      tabIndex={disabled ? -1 : 0}
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={359}
      aria-valuenow={Math.round(angle)}
      aria-disabled={disabled || undefined}
      onPointerDown={(e) => {
        if (disabled) return;
        e.currentTarget.setPointerCapture(e.pointerId);
        pick(e);
      }}
      onPointerMove={(e) => {
        if (!disabled && e.currentTarget.hasPointerCapture(e.pointerId)) pick(e);
      }}
      onPointerUp={(e) => e.currentTarget.releasePointerCapture(e.pointerId)}
      onKeyDown={onKeyDown}
    >
      <circle r="45" className="glb-dial-ring" />
      <line
        x1="0"
        y1="0"
        x2="0"
        y2="-40"
        className="glb-dial-needle"
        transform={`rotate(${angle})`}
      />
      <circle r="4" className="glb-dial-hub" />
    </svg>
  );
}
