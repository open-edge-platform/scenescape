// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useRef, useState } from "react";
import {
  DEFAULT_UI_VARIANTS,
  UI_VARIANT_OPTIONS,
  useUiVariantsStore,
  type UiVariantKey,
  type UiVariants,
} from "../lib/uiVariants";
import "./VariantsPanel.css";

const GROUP_LABELS: Record<UiVariantKey, string> = {
  auto: "OSM auto-generate",
  calibrate: "Calibrate layout",
  heading: "GLB heading",
};

const OPTION_LABELS: { [K in UiVariantKey]: Record<UiVariants[K], string> } = {
  auto: { analytics: "Analytics menu", generate: "Generate menu" },
  calibrate: { current: "Wizard + floating feed", classic: "Classic" },
  heading: { gizmo: "Rotate tool", numeric: "Number field", both: "Both" },
};

function VariantGroup<K extends UiVariantKey>({ name }: { name: K }) {
  const value = useUiVariantsStore((s) => s.variants[name]);
  const setVariant = useUiVariantsStore((s) => s.setVariant);
  return (
    <fieldset className="ss-variants-group">
      <legend>{GROUP_LABELS[name]}</legend>
      {UI_VARIANT_OPTIONS[name].map((option) => (
        <label key={option} className="ss-variants-option">
          <input
            type="radio"
            name={`ss-variant-${name}`}
            checked={value === option}
            onChange={() => setVariant(name, option)}
          />
          <span>
            {OPTION_LABELS[name][option]}
            {option === DEFAULT_UI_VARIANTS[name] ? " (current)" : ""}
          </span>
        </label>
      ))}
    </fieldset>
  );
}

/** "Variants" button + popover for the user-test UI switches. */
export function VariantsPanel() {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const reset = useUiVariantsStore((s) => s.reset);

  useEffect(() => {
    if (!open) {
      return;
    }
    const onDown = (ev: PointerEvent) => {
      if (!rootRef.current?.contains(ev.target as Node)) {
        setOpen(false);
      }
    };
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        setOpen(false);
      }
    };
    window.addEventListener("pointerdown", onDown);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("pointerdown", onDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <div className="ss-variants" ref={rootRef}>
      <button
        type="button"
        className="ss-area-bar-btn"
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        <i className="bi bi-sliders" aria-hidden="true" /> Variants
      </button>
      {open ? (
        <div
          className="ss-variants-popover"
          role="dialog"
          aria-label="Variants"
        >
          <VariantGroup name="auto" />
          <VariantGroup name="calibrate" />
          <VariantGroup name="heading" />
          <button type="button" className="ss-area-bar-btn" onClick={reset}>
            Reset all
          </button>
        </div>
      ) : null}
    </div>
  );
}
