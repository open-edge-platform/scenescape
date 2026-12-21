// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useState } from "react";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { useAppToast } from "../components/ToastProvider";
import type { GeoBounds } from "../lib/geoCoords";
import { osmErrorMessage } from "../lib/osmSuggest";
import {
  DEFAULT_MIN_TRIPWIRE_TYPES,
  fetchOsmTripwireCategories,
  suggestOsmTripwires,
  type OsmTripwireCategories,
} from "../lib/osmTripwire";
import "./OsmTripwireDialog.css";

type Props = {
  open: boolean;
  sceneId: string;
  authToken: string;
  /** Select-area box; when set, suggestions are limited to it. */
  bbox?: GeoBounds | null;
  onClose: () => void;
  /** Called after a successful suggestion, before `onClose`. */
  onDone?: () => void;
};

/** Pick OSM categories and add the tripwires between them as unsaved tripwires. */
export function OsmTripwireDialog({
  open,
  sceneId,
  authToken,
  bbox = null,
  onClose,
  onDone,
}: Props) {
  const toast = useAppToast();
  const [categories, setCategories] = useState<OsmTripwireCategories | null>(
    null,
  );
  const [loadError, setLoadError] = useState<string | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!open) {
      return;
    }
    setSelected([]);
    setLoadError(null);
    let cancelled = false;
    fetchOsmTripwireCategories(authToken)
      .then((data) => {
        if (!cancelled) {
          setCategories(data);
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setLoadError(
            osmErrorMessage(err, "Could not load tripwire categories."),
          );
        }
      });
    return () => {
      cancelled = true;
    };
  }, [open, authToken]);

  const minTypes = categories?.limits.min_types ?? DEFAULT_MIN_TRIPWIRE_TYPES;
  // Keep the category list order so the request is deterministic.
  const types = (categories?.categories ?? [])
    .map((c) => c.key)
    .filter((key) => selected.includes(key));
  const canSuggest =
    categories !== null &&
    loadError === null &&
    types.length >= minTypes &&
    !busy;

  const toggle = (key: string) => {
    setSelected((prev) =>
      prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key],
    );
  };

  const onSuggest = async () => {
    if (!canSuggest) {
      return;
    }
    setBusy(true);
    try {
      const result = await suggestOsmTripwires(
        authToken,
        sceneId,
        types,
        bbox,
        minTypes,
      );
      toast.show(result.message, result.ok ? "ok" : "bad");
      if (result.ok) {
        onDone?.();
        onClose();
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <ConfirmDialog
      open={open}
      title={bbox ? "Suggest tripwires in area" : "Suggest tripwires from OSM"}
      confirmLabel="Suggest"
      cancelLabel="Cancel"
      danger={false}
      busy={busy}
      confirmDisabled={!canSuggest}
      onConfirm={() => void onSuggest()}
      onCancel={() => {
        if (!busy) {
          onClose();
        }
      }}
    >
      {loadError ? (
        <p className="text-danger small" role="alert">
          {loadError}
        </p>
      ) : null}
      {!categories && !loadError ? (
        <p className="text-muted small">Loading categories…</p>
      ) : null}
      {categories ? (
        <>
          <p className="small">
            {`Select at least ${minTypes} categories. Tripwires between the selected categories are added unsaved.`}
          </p>
          {categories.categories.map((c) => {
            const checked = selected.includes(c.key);
            const classes = [
              "ss-osm-cat",
              checked ? "is-selected" : "",
              busy ? "is-disabled" : "",
            ]
              .filter(Boolean)
              .join(" ");
            return (
              <label key={c.key} className={classes}>
                <input
                  type="checkbox"
                  className="ss-osm-cat-input"
                  checked={checked}
                  disabled={busy}
                  onChange={() => toggle(c.key)}
                />
                <span className="ss-osm-cat-body">
                  <span className="ss-osm-cat-label">{c.label}</span>
                  <span className="ss-osm-cat-ways">
                    {c.way_types.join(", ")}
                  </span>
                </span>
              </label>
            );
          })}
          {types.length < minTypes ? (
            <small className="form-text text-muted d-block">
              {`Select at least ${minTypes} categories.`}
            </small>
          ) : null}
        </>
      ) : null}
      {bbox ? (
        <small className="form-text text-muted d-block">
          Only the selected area is searched.
        </small>
      ) : null}
    </ConfirmDialog>
  );
}
