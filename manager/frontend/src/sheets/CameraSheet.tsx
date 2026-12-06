// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useState, type FormEvent } from "react";
import { Drawer } from "../components/Drawer";
import { TextField } from "../components/TextField";
import { SelectField } from "../components/SelectField";
import { Button } from "../components/Button";
import { FormSection } from "../components/FormSection";
import { FormShell } from "../components/FormShell";
import { useFormDirty } from "../components/useFormDirty";
import { api, type CameraPipelineState, type RestError } from "../lib/rest";
import { cameraIdError, cameraIdHint } from "../lib/validators";
import { useAppToast } from "../components/ToastProvider";

export type SceneOption = { id: string; name: string };

type Props = {
  open: boolean;
  mode: "create" | "edit";
  sceneId: string;
  scenes?: SceneOption[];
  /** REST camera uid (sensor_id) for edit */
  sensorUid?: string | null;
  authToken: string;
  onClose: () => void;
  onSaved: (payload?: Record<string, unknown>) => void;
};

export function CameraSheet({
  open,
  mode,
  sceneId,
  scenes = [],
  sensorUid,
  authToken,
  onClose,
  onSaved,
}: Props) {
  const toast = useAppToast();
  const [sensorId, setSensorId] = useState("");
  const [name, setName] = useState("");
  const [scene, setScene] = useState(sceneId);
  const [poseLocked, setPoseLocked] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(mode === "create");
  const [pipelineState, setPipelineState] =
    useState<CameraPipelineState | null>(null);
  const [pipeline, setPipeline] = useState("");
  const [initialPipeline, setInitialPipeline] = useState("");
  const { dirty, markDirty, resetDirty } = useFormDirty(loaded);

  useEffect(() => {
    if (!open) {
      return;
    }
    let cancelled = false;
    const load =
      mode === "edit" && sensorUid
        ? api.getCameraPipeline(authToken, sensorUid)
        : api.getPipelineOptions(authToken);
    load
      .then((state) => {
        if (cancelled) {
          return;
        }
        const current = state.pipeline == null ? "" : String(state.pipeline);
        setPipelineState(state);
        setPipeline(current);
        setInitialPipeline(current);
      })
      .catch(() => {
        // Pipelines are optional (MLOps Flow); the rest of the form still works.
        if (!cancelled) {
          setPipelineState(null);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [open, mode, sensorUid, authToken]);

  useEffect(() => {
    if (!open) {
      return;
    }
    setError(null);
    setScene(sceneId);
    resetDirty();
    if (mode === "create") {
      setSensorId("");
      setName("");
      setPoseLocked(true);
      setLoaded(true);
      return;
    }
    setLoaded(false);
    if (!sensorUid) {
      return;
    }
    let cancelled = false;
    setBusy(true);
    api
      .getCamera(authToken, sensorUid)
      .then((cam) => {
        if (cancelled) {
          return;
        }
        setSensorId(String(cam.sensor_id || cam.uid || sensorUid));
        setName(String(cam.name || ""));
        if (cam.scene) {
          setScene(String(cam.scene));
        }
        setPoseLocked(
          Array.isArray(cam.transforms) && cam.transforms.length > 0
            ? true
            : Boolean(cam.pose_locked),
        );
        setLoaded(true);
        resetDirty();
      })
      .catch((e: RestError) => {
        if (!cancelled) {
          setError(e.message || "Failed to load camera");
        }
      })
      .finally(() => {
        if (!cancelled) {
          setBusy(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [open, mode, sensorUid, authToken, sceneId, resetDirty]);

  const mlopsFlow = Boolean(pipelineState?.enabled);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!scene.trim()) {
      setError("Scene is required");
      return;
    }
    const idError = cameraIdError(sensorId, { mlopsFlow });
    if (idError) {
      setError(idError);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      let saved: Record<string, unknown> | undefined;
      if (mode === "create") {
        saved = await api.createCamera(authToken, {
          sensor_id: sensorId.trim(),
          name: name.trim(),
          scene: scene.trim(),
          pose_locked: poseLocked,
        });
        toast.show("Camera created", "ok");
      } else if (sensorUid) {
        saved = await api.updateCamera(authToken, sensorUid, {
          sensor_id: sensorId.trim(),
          name: name.trim(),
          scene: scene.trim(),
          pose_locked: poseLocked,
        });
        toast.show("Camera updated", "ok");
      }
      resetDirty();
      const savedUid = String(
        saved?.uid ?? saved?.sensor_id ?? sensorId.trim(),
      );
      if (pipelineState?.enabled && pipeline !== initialPipeline && savedUid) {
        try {
          const result = await api.setCameraPipeline(
            authToken,
            savedUid,
            pipeline === "" ? null : Number(pipeline),
          );
          result.warnings.forEach((w) => toast.show(w, "info"));
        } catch (err) {
          toast.show(
            `Camera saved, but the pipeline was not applied: ${(err as RestError).message}`,
            "bad",
          );
        }
      }
      onSaved(saved);
      onClose();
    } catch (err) {
      const re = err as RestError;
      setError(re.message || "Save failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Drawer
      open={open}
      title={mode === "create" ? "New camera" : "Edit camera"}
      onClose={onClose}
      dirty={dirty}
      actions={
        <Button
          variant="primary"
          disabled={busy || !dirty}
          form="ss-cam-sheet-form"
          type="submit"
          title={dirty ? "Save changes" : "No unsaved changes"}
          className={dirty ? "ss-btn--dirty" : undefined}
        >
          {busy
            ? "Saving…"
            : mode === "create"
              ? "Add camera"
              : dirty
                ? "Save"
                : "Saved"}
        </Button>
      }
    >
      <FormShell
        id="ss-cam-sheet-form"
        className="ss-drawer-form"
        error={error}
        hint={busy && mode === "edit" && !loaded ? "Loading camera…" : null}
        busy={busy}
        onSubmit={submit}
      >
        {scenes.length > 0 ? (
          <FormSection
            id="ss-cam-placement"
            title="Placement"
            description="Scene that owns this camera."
          >
            <SelectField
              id="ss-cam-scene"
              label="Scene"
              value={scene}
              onChange={(ev) => {
                setScene(ev.target.value);
                markDirty();
              }}
              required
              disabled={busy}
            >
              <option value="">Select scene…</option>
              {scenes.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </SelectField>
          </FormSection>
        ) : null}
        <FormSection
          id="ss-cam-identity"
          title="Identity"
          description="Must match the analytics pipeline camera id."
        >
          <TextField
            id="ss-cam-sensor-id"
            label="Camera ID"
            value={sensorId}
            onChange={(ev) => {
              setSensorId(ev.target.value);
              markDirty();
            }}
            error={
              sensorId.trim()
                ? cameraIdError(sensorId, { mlopsFlow })
                : null
            }
            title={cameraIdHint(mlopsFlow)}
            required
            disabled={busy}
          />
          <TextField
            id="ss-cam-name"
            label="Name"
            value={name}
            onChange={(ev) => {
              setName(ev.target.value);
              markDirty();
            }}
            required
            disabled={busy}
          />
          <label className="ss-check-row">
            <input
              type="checkbox"
              id="ss-cam-pose-locked"
              checked={poseLocked}
              disabled={busy}
              onChange={(ev) => {
                setPoseLocked(ev.target.checked);
                markDirty();
              }}
            />
            Pose locked
          </label>
          <p className="ss-drawer-hint">
            When locked, live MQTT extrinsics and optics are ignored and stored
            calibration is used. Calibrate after creating so detections land
            correctly on the map.
          </p>
        </FormSection>
        {pipelineState ? (
          <FormSection
            id="ss-cam-pipeline"
            title="Pipeline"
            description="Selecting a pipeline starts it on DL Streamer Pipeline Server for this camera; changing or clearing it stops the running instance."
          >
            <SelectField
              id="ss-cam-pipeline-select"
              label="Pipeline"
              value={pipeline}
              onChange={(ev) => {
                setPipeline(ev.target.value);
                markDirty();
              }}
              disabled={busy || !pipelineState.enabled}
              title={
                pipelineState.enabled ? undefined : pipelineState.disabledHint
              }
            >
              <option value="">None</option>
              {pipelineState.options.map((p) => (
                <option key={p.id} value={String(p.id)}>
                  {p.name}
                </option>
              ))}
            </SelectField>
            {!pipelineState.enabled ? (
              <p className="ss-drawer-hint" id="pipeline-mlops-flow-disabled">
                {pipelineState.disabledHint}
              </p>
            ) : null}
            {pipelineState.dlspsInstanceId ? (
              <p className="ss-drawer-hint" id="ss-cam-dlsps-instance">
                DLSPS instance: {pipelineState.dlspsInstanceId}
              </p>
            ) : null}
            {pipelineState.status ? (
              <p className="ss-drawer-hint" id="ss-cam-dlsps-status">
                DLSPS state: {pipelineState.status}
              </p>
            ) : null}
            {pipelineState.message ? (
              <p className="ss-drawer-hint" id="ss-cam-dlsps-message">
                {pipelineState.message}
              </p>
            ) : null}
          </FormSection>
        ) : null}
      </FormShell>
    </Drawer>
  );
}
