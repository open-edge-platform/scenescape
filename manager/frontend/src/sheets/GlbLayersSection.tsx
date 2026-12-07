// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useCallback, useEffect, useRef, useState, type ChangeEvent } from "react";
import { Button } from "../components/Button";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { FormSection } from "../components/FormSection";
import { TextField } from "../components/TextField";
import { GlbHeadingDial } from "./GlbHeadingDial";
import {
  anchorTooFar,
  anchorToDraft,
  MAX_ANCHOR_DISTANCE_KM,
  parseAnchorDraft,
  type AnchorDraft,
  type LatLng,
} from "../lib/glbAlignment";
import { glbApi, type GlbLayer, type GlbPreview } from "../lib/glbApi";
import "./GlbLayersSection.css";

type Props = {
  authToken: string;
  sceneId: string;
  /** GLB layers only apply to geospatial scenes. */
  enabled: boolean;
  /** Saved map centre; the server rejects anchors farther than the limit from it. */
  center: LatLng | null;
  /** Re-read the scene form values after a layer write changed the map pose. */
  onSceneChanged: () => Promise<void>;
};

function messageOf(err: unknown): string {
  if (err && typeof err === "object" && "message" in err) {
    const message = (err as { message: unknown }).message;
    if (typeof message === "string" && message) return message;
  }
  return "Request failed";
}

function AnchorFields({
  draft,
  onChange,
  disabled,
  idPrefix,
}: {
  draft: AnchorDraft;
  onChange: (next: AnchorDraft) => void;
  disabled: boolean;
  idPrefix: string;
}) {
  const set = (key: keyof AnchorDraft) => (e: ChangeEvent<HTMLInputElement>) =>
    onChange({ ...draft, [key]: e.target.value });
  return (
    <div className="glb-anchor-fields">
      <TextField
        id={`${idPrefix}-lat`}
        label="Latitude"
        inputMode="decimal"
        value={draft.lat}
        onChange={set("lat")}
        disabled={disabled}
      />
      <TextField
        id={`${idPrefix}-lng`}
        label="Longitude"
        inputMode="decimal"
        value={draft.lng}
        onChange={set("lng")}
        disabled={disabled}
      />
      <TextField
        id={`${idPrefix}-heading`}
        label="Heading (deg)"
        inputMode="decimal"
        value={draft.heading}
        onChange={set("heading")}
        disabled={disabled}
      />
    </div>
  );
}

export function GlbLayersSection({
  authToken,
  sceneId,
  enabled,
  center,
  onSceneChanged,
}: Props) {
  const [layers, setLayers] = useState<GlbLayer[]>([]);
  const [maxLayers, setMaxLayers] = useState(0);
  const [drafts, setDrafts] = useState<Record<string, AnchorDraft>>({});
  const [staged, setStaged] = useState<GlbPreview | null>(null);
  const [stagedDraft, setStagedDraft] = useState<AnchorDraft>({
    lat: "",
    lng: "",
    heading: "0",
  });
  const [pendingRemove, setPendingRemove] = useState<GlbLayer | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const addInput = useRef<HTMLInputElement | null>(null);
  const replaceInputs = useRef<Record<string, HTMLInputElement | null>>({});

  const refresh = useCallback(async () => {
    const data = await glbApi.listLayers(authToken, sceneId);
    setLayers(data.layers);
    setMaxLayers(data.max_layers);
    setDrafts(
      Object.fromEntries(
        data.layers.map((layer) => [layer.id, anchorToDraft(layer.anchor)]),
      ),
    );
  }, [authToken, sceneId]);

  useEffect(() => {
    if (!enabled) return;
    refresh().catch((err) => setError(messageOf(err)));
  }, [enabled, refresh]);

  /** Run one action; reload the layers and the scene form when it writes. */
  const run = async (action: () => Promise<void>, writes = true) => {
    setBusy(true);
    setError(null);
    try {
      await action();
      if (writes) {
        await refresh();
        await onSceneChanged();
      }
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
    }
  };

  const stagePreview = (file: File) =>
    run(async () => {
      const preview = await glbApi.stagePreview(authToken, sceneId, file);
      setStaged(preview);
      setStagedDraft(anchorToDraft(preview.anchor));
    }, false);

  const checkedAnchor = (draft: AnchorDraft) => {
    const parsed = parseAnchorDraft(draft);
    if ("error" in parsed) {
      setError(parsed.error);
      return null;
    }
    if (anchorTooFar(parsed.anchor, center)) {
      setError(`Anchor must be within ${MAX_ANCHOR_DISTANCE_KM} km of the map center.`);
      return null;
    }
    return parsed.anchor;
  };

  const addStaged = (place: boolean) => {
    const anchor = checkedAnchor(stagedDraft);
    if (!staged || !anchor) return;
    void run(async () => {
      await glbApi.createLayer(authToken, sceneId, {
        token: staged.token,
        anchor,
        enabled: place,
      });
      setStaged(null);
    });
  };

  const saveLayer = (layer: GlbLayer) => {
    const anchor = checkedAnchor(drafts[layer.id]);
    if (!anchor) return;
    void run(async () => {
      await glbApi.updateLayer(authToken, sceneId, layer.id, { anchor });
    });
  };

  const togglePlaced = (layer: GlbLayer) =>
    void run(async () => {
      await glbApi.updateLayer(authToken, sceneId, layer.id, {
        enabled: !layer.enabled,
      });
    });

  const replaceFile = (layer: GlbLayer, file: File) =>
    void run(async () => {
      const preview = await glbApi.stagePreview(authToken, sceneId, file);
      await glbApi.createLayer(authToken, sceneId, {
        token: preview.token,
        anchor: layer.anchor,
        enabled: layer.enabled,
        layer_id: layer.id,
      });
    });

  const confirmRemove = () => {
    const layer = pendingRemove;
    setPendingRemove(null);
    if (!layer) return;
    void run(async () => {
      await glbApi.removeLayer(authToken, sceneId, layer.id);
    });
  };

  const atLimit = maxLayers > 0 && layers.length >= maxLayers;

  return (
    <FormSection
      title="GLB layers"
      description="Stack geospatial 3D models on the map. Place a layer to show it; set its latitude, longitude and heading."
    >
      {!enabled ? (
        <p className="glb-hint">
          Set the map type to Geospatial Map to add GLB layers.
        </p>
      ) : (
        <div className="glb-layers">
          <div className="glb-toolbar">
            <input
              ref={addInput}
              type="file"
              accept=".glb"
              hidden
              onChange={(e) => {
                const file = e.target.files?.[0];
                e.target.value = "";
                if (file) void stagePreview(file);
              }}
            />
            <Button
              disabled={busy || atLimit}
              onClick={() => addInput.current?.click()}
            >
              Add GLB file
            </Button>
            <span className="glb-count">
              {layers.length} of {maxLayers || "?"} layers
            </span>
          </div>

          {error ? (
            <div className="ss-text-field-error" role="alert">
              {error}
            </div>
          ) : null}

          {staged ? (
            <div className="glb-card">
              <img
                className="glb-preview"
                src={staged.preview_url}
                alt="Top view of the staged GLB file"
              />
              <p className="glb-meta">
                Footprint {staged.footprint_m.width.toFixed(1)} x{" "}
                {staged.footprint_m.height.toFixed(1)} m
              </p>
              <div className="glb-edit-row">
                <AnchorFields
                  draft={stagedDraft}
                  onChange={setStagedDraft}
                  disabled={busy}
                  idPrefix="glb-staged"
                />
                <GlbHeadingDial
                  label="Staged GLB heading"
                  value={Number(stagedDraft.heading) || 0}
                  onChange={(heading) =>
                    setStagedDraft({ ...stagedDraft, heading: String(heading) })
                  }
                  disabled={busy}
                />
              </div>
              <div className="glb-actions">
                <Button
                  variant="primary"
                  disabled={busy}
                  onClick={() => addStaged(true)}
                >
                  Add and place
                </Button>
                <Button disabled={busy} onClick={() => addStaged(false)}>
                  Add without placing
                </Button>
                <Button
                  variant="ghost"
                  disabled={busy}
                  onClick={() => setStaged(null)}
                >
                  Discard
                </Button>
              </div>
            </div>
          ) : null}

          {layers.map((layer) => {
            const draft = drafts[layer.id] ?? anchorToDraft(layer.anchor);
            return (
              <div className="glb-card" key={layer.id}>
                <div className="glb-card-head">
                  <strong>
                    {layer.order + 1}. {layer.filename}
                  </strong>
                  <label className="glb-placed">
                    <input
                      type="checkbox"
                      checked={layer.enabled}
                      disabled={busy}
                      onChange={() => togglePlaced(layer)}
                    />
                    Placed
                  </label>
                </div>
                <p className="glb-meta">
                  Footprint {layer.footprint_m.width.toFixed(1)} x{" "}
                  {layer.footprint_m.height.toFixed(1)} m
                </p>
                <div className="glb-edit-row">
                  <AnchorFields
                    draft={draft}
                    onChange={(next) =>
                      setDrafts((prev) => ({ ...prev, [layer.id]: next }))
                    }
                    disabled={busy}
                    idPrefix={`glb-${layer.id}`}
                  />
                  <GlbHeadingDial
                    label={`Heading of ${layer.filename}`}
                    value={Number(draft.heading) || 0}
                    onChange={(heading) =>
                      setDrafts((prev) => ({
                        ...prev,
                        [layer.id]: { ...draft, heading: String(heading) },
                      }))
                    }
                    disabled={busy}
                  />
                </div>
                <div className="glb-actions">
                  <Button disabled={busy} onClick={() => saveLayer(layer)}>
                    Save position
                  </Button>
                  <Button
                    disabled={busy}
                    onClick={() => replaceInputs.current[layer.id]?.click()}
                  >
                    Replace file
                  </Button>
                  <input
                    ref={(el) => {
                      replaceInputs.current[layer.id] = el;
                    }}
                    type="file"
                    accept=".glb"
                    hidden
                    onChange={(e) => {
                      const file = e.target.files?.[0];
                      e.target.value = "";
                      if (file) replaceFile(layer, file);
                    }}
                  />
                  <a
                    className="ss-btn ss-btn--ghost"
                    href={layer.download_url}
                    download={layer.filename}
                  >
                    Download
                  </a>
                  <Button
                    variant="danger"
                    disabled={busy}
                    onClick={() => setPendingRemove(layer)}
                  >
                    Remove
                  </Button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      <ConfirmDialog
        open={pendingRemove !== null}
        title="Remove GLB layer?"
        danger
        confirmLabel="Remove"
        busy={busy}
        onConfirm={confirmRemove}
        onCancel={() => setPendingRemove(null)}
      >
        {pendingRemove ? `${pendingRemove.filename} will be deleted from the scene.` : null}
      </ConfirmDialog>
    </FormSection>
  );
}
