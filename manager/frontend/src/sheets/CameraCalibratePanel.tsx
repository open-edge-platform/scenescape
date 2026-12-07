// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type CSSProperties,
  type FormEvent,
} from "react";
import { WorkspacePanel } from "../components/WorkspacePanel";
import { FormSection } from "../components/FormSection";
import { TextField } from "../components/TextField";
import { SelectField } from "../components/SelectField";
import { Button } from "../components/Button";
import {
  PanelLayoutToggle,
  chooseAutoPanelLayout,
  readPanelLayoutMode,
  writePanelLayoutMode,
  type PanelLayout,
  type PanelLayoutMode,
} from "../components/PanelLayoutToggle";
import { api, type CameraPipelineState, type RestError } from "../lib/rest";
import { useAppToast } from "../components/ToastProvider";
import { WorkspaceSplitter } from "../scene/WorkspaceSplitter";
import {
  CAL_PANEL_SIZE_KEY,
  useWorkspaceDensity,
} from "../scene/useWorkspaceDensity";
import "./CameraCalibratePanel.css";
import "../components/PanelLayoutToggle.css";

type Props = {
  open: boolean;
  /** Django DB pk as string (from bootstrap cameras[].id) */
  cameraPk: string;
  /** sensor_id for REST (from bootstrap cameras[].sensorId) */
  sensorId: string;
  /** Bootstrap camera name (shown before REST returns). */
  cameraName?: string;
  sceneId: string;
  authToken: string;
  /** Advanced pipeline fields only exist on Kubernetes deploys (matches CamCalibrateForm). */
  isKubernetes: boolean;
  onClose: () => void;
  onSaved: () => void;
};

type FocalLock = { fx: boolean; fy: boolean };

type NumMap = Record<string, string>;

type CalibratePose = {
  ok?: boolean;
  empty?: boolean;
  error?: string;
  transform_type?: string | null;
  transforms?: number[] | null;
};

function numStr(v: unknown, fallback = ""): string {
  if (v === null || v === undefined || v === "") {
    return fallback;
  }
  return String(v);
}

function parseNum(s: string): number | undefined {
  const t = s.trim();
  if (!t) {
    return undefined;
  }
  const n = Number(t);
  return Number.isFinite(n) ? n : undefined;
}

function resolutionParts(resolution: unknown): {
  width: string;
  height: string;
} {
  if (Array.isArray(resolution) && resolution.length >= 2) {
    return { width: numStr(resolution[0]), height: numStr(resolution[1]) };
  }
  if (resolution && typeof resolution === "object") {
    const r = resolution as Record<string, unknown>;
    return { width: numStr(r.width), height: numStr(r.height) };
  }
  return { width: "", height: "" };
}

function requestIframePose(
  iframe: HTMLIFrameElement,
  timeoutMs = 8000,
): Promise<CalibratePose> {
  return new Promise((resolve, reject) => {
    const win = iframe.contentWindow;
    if (!win) {
      reject(new Error("Calibration viewport is not ready"));
      return;
    }
    const timer = window.setTimeout(() => {
      window.removeEventListener("message", onMsg);
      reject(new Error("Timed out waiting for calibration pose"));
    }, timeoutMs);
    const onMsg = (ev: MessageEvent) => {
      if (ev.origin !== window.location.origin) {
        return;
      }
      if (!ev.data || ev.data.type !== "ss-calibrate-pose") {
        return;
      }
      window.clearTimeout(timer);
      window.removeEventListener("message", onMsg);
      resolve(ev.data as CalibratePose);
    };
    window.addEventListener("message", onMsg);
    win.postMessage(
      { type: "ss-calibrate-request-pose" },
      window.location.origin,
    );
  });
}

/**
 * Full-viewport camera calibrate / settings panel.
 * Settings persist via REST; live preview + 3D map stay in the Django embed.
 */
export function CameraCalibratePanel({
  open,
  cameraPk,
  sensorId,
  cameraName = "",
  sceneId,
  authToken,
  isKubernetes,
  onClose,
  onSaved,
}: Props) {
  const toast = useAppToast();
  const iframeRef = useRef<HTMLIFrameElement>(null);
  const lockFocalRef = useRef<FocalLock>({ fx: true, fy: true });
  const [layoutMode, setLayoutMode] = useState<PanelLayoutMode>(() =>
    typeof window !== "undefined" ? readPanelLayoutMode() : "auto",
  );
  const [autoLayout, setAutoLayout] = useState<PanelLayout>(() =>
    typeof window !== "undefined" ? chooseAutoPanelLayout() : "stack",
  );
  const [name, setName] = useState("");
  const [sensorIdEdit, setSensorIdEdit] = useState(sensorId);
  const [intrinsics, setIntrinsics] = useState<NumMap>({
    fx: "",
    fy: "",
    cx: "",
    cy: "",
  });
  const [distortion, setDistortion] = useState<NumMap>({
    k1: "",
    k2: "",
    p1: "",
    p2: "",
    k3: "",
  });
  /** Per-axis: when true, the focal length is a known constraint (not estimated). */
  const [lockFocal, setLockFocal] = useState<FocalLock>({ fx: true, fy: true });
  const [width, setWidth] = useState("");
  const [height, setHeight] = useState("");
  const [cvSubsystem, setCvSubsystem] = useState("AUTO");
  const [undistort, setUndistort] = useState(false);
  const [modelconfig, setModelconfig] = useState("model_config.json");
  const [useCameraPipeline, setUseCameraPipeline] = useState(false);
  const [cameraPipeline, setCameraPipeline] = useState("");
  const [command, setCommand] = useState("");
  const [camerachain, setCamerachain] = useState("");
  const [detectionLabels, setDetectionLabels] = useState("");
  /** True when GET included redacted-sensitive pipeline fields (superuser). */
  const [k8sPipelineKnown, setK8sPipelineKnown] = useState(false);
  /** True after the operator edits K8s pipeline / source fields this session. */
  const [k8sPipelineDirty, setK8sPipelineDirty] = useState(false);
  const [pipelineState, setPipelineState] =
    useState<CameraPipelineState | null>(null);
  const [pipeline, setPipeline] = useState("");
  const [initialPipeline, setInitialPipeline] = useState("");
  const [poseLocked, setPoseLocked] = useState(true);
  const [poseOrigin, setPoseOrigin] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [dirty, setDirty] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [iframeReady, setIframeReady] = useState(false);

  lockFocalRef.current = lockFocal;
  const hasAdvanced = isKubernetes;
  const distortionEditable = isKubernetes;

  const markDirty = useCallback(() => {
    if (loaded) {
      setDirty(true);
    }
  }, [loaded]);

  const markK8sPipelineDirty = useCallback(() => {
    setK8sPipelineDirty(true);
    if (loaded) {
      setDirty(true);
    }
  }, [loaded]);

  const pushOpticsToIframe = useCallback(
    (nextIn: NumMap, nextDist: NumMap, locked: FocalLock) => {
      const win = iframeRef.current?.contentWindow;
      if (!win) {
        return;
      }
      win.postMessage(
        {
          type: "ss-calibrate-optics-set",
          intrinsics: nextIn,
          distortion: nextDist,
          fixIntrinsics: { fx: locked.fx, fy: locked.fy },
        },
        window.location.origin,
      );
    },
    [],
  );

  useEffect(() => {
    if (!open || !sensorId) {
      return;
    }
    let cancelled = false;
    setBusy(true);
    setError(null);
    setDirty(false);
    setLoaded(false);
    setLockFocal({ fx: true, fy: true });
    setIframeReady(false);
    setK8sPipelineKnown(false);
    setK8sPipelineDirty(false);
    setCommand("");
    setCamerachain("");
    setCameraPipeline("");
    setDetectionLabels("");
    if (cameraName) {
      setName(cameraName);
    }
    api
      .getCamera(authToken, sensorId)
      .then((cam) => {
        if (cancelled) {
          return;
        }
        setName(String(cam.name || cameraName || ""));
        setSensorIdEdit(String(cam.sensor_id || cam.uid || sensorId));
        const inn =
          cam.intrinsics && typeof cam.intrinsics === "object"
            ? (cam.intrinsics as Record<string, unknown>)
            : {};
        setIntrinsics({
          fx: numStr(inn.fx),
          fy: numStr(inn.fy),
          cx: numStr(inn.cx),
          cy: numStr(inn.cy),
        });
        const dist =
          cam.distortion && typeof cam.distortion === "object"
            ? (cam.distortion as Record<string, unknown>)
            : {};
        setDistortion({
          k1: numStr(dist.k1),
          k2: numStr(dist.k2),
          p1: numStr(dist.p1),
          p2: numStr(dist.p2),
          k3: numStr(dist.k3),
        });
        const res = resolutionParts(cam.resolution);
        setWidth(res.width);
        setHeight(res.height);
        // Mirrors CamCalibrateForm: calibrated cameras open locked, others keep the stored value.
        setPoseLocked(
          Array.isArray(cam.transforms) && cam.transforms.length > 0
            ? true
            : Boolean(cam.pose_locked),
        );
        const provenance =
          cam.pose_provenance && typeof cam.pose_provenance === "object"
            ? (cam.pose_provenance as Record<string, unknown>)
            : {};
        setPoseOrigin(
          String(cam.calibration_origin || provenance.origin || ""),
        );
        if (hasAdvanced) {
          setCvSubsystem(String(cam.cv_subsystem || "AUTO"));
          setUndistort(Boolean(cam.undistort));
          setModelconfig(String(cam.modelconfig || "model_config.json"));
          setUseCameraPipeline(Boolean(cam.use_camera_pipeline));
          setDetectionLabels(String(cam.detection_labels || ""));
          // Sensitive fields may be redacted for non-superusers — track presence.
          const hasPipeline = Object.prototype.hasOwnProperty.call(
            cam,
            "camera_pipeline",
          );
          const hasCommand = Object.prototype.hasOwnProperty.call(
            cam,
            "command",
          );
          const hasChain = Object.prototype.hasOwnProperty.call(
            cam,
            "camerachain",
          );
          setK8sPipelineKnown(hasPipeline || hasCommand || hasChain);
          if (hasPipeline) {
            setCameraPipeline(String(cam.camera_pipeline || ""));
          }
          if (hasCommand) {
            setCommand(String(cam.command || ""));
          }
          if (hasChain) {
            setCamerachain(String(cam.camerachain || ""));
          }
        }
        setLoaded(true);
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
  }, [open, sensorId, cameraName, authToken, hasAdvanced]);

  useEffect(() => {
    if (!open || !sensorId) {
      return;
    }
    let cancelled = false;
    api
      .getCameraPipeline(authToken, sensorId)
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
        if (!cancelled) {
          setPipelineState(null);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [open, sensorId, authToken]);

  useEffect(() => {
    if (!open) {
      return;
    }
    const onMessage = (ev: MessageEvent) => {
      if (ev.origin !== window.location.origin) {
        return;
      }
      if (!ev.data || typeof ev.data !== "object") {
        return;
      }
      if (ev.data.type === "ss-calibrate-done") {
        toast.show("Camera calibration saved", "ok");
        onSaved();
        onClose();
        return;
      }
      if (ev.data.type === "ss-calibrate-points-changed") {
        setDirty(true);
        return;
      }
      if (ev.data.type === "ss-calibrate-optics") {
        const nextIn = ev.data.intrinsics as NumMap | undefined;
        const nextDist = ev.data.distortion as NumMap | undefined;
        const locked = lockFocalRef.current;
        if (nextIn) {
          setIntrinsics((prev) => {
            const next = { ...prev, ...nextIn };
            if (locked.fx) {
              next.fx = prev.fx;
            }
            if (locked.fy) {
              next.fy = prev.fy;
            }
            return next;
          });
        }
        if (nextDist && distortionEditable) {
          setDistortion((prev) => ({ ...prev, ...nextDist }));
        }
      }
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [open, onClose, onSaved, toast, distortionEditable]);

  useEffect(() => {
    if (!open || !loaded || !iframeReady) {
      return;
    }
    pushOpticsToIframe(intrinsics, distortion, lockFocal);
  }, [
    open,
    loaded,
    iframeReady,
    intrinsics,
    distortion,
    lockFocal,
    pushOpticsToIframe,
  ]);

  useEffect(() => {
    const recompute = () => setAutoLayout(chooseAutoPanelLayout());
    recompute();
    window.addEventListener("resize", recompute);
    return () => window.removeEventListener("resize", recompute);
  }, []);

  const setCalLayoutMode = useCallback((mode: PanelLayoutMode) => {
    setLayoutMode(mode);
    writePanelLayoutMode(mode);
  }, []);

  const resolvedLayout: PanelLayout =
    layoutMode === "auto" ? autoLayout : layoutMode;
  const { panelSizePx, setPanelSizePx } = useWorkspaceDensity(resolvedLayout, {
    storageKey: CAL_PANEL_SIZE_KEY,
    enableFocus: false,
  });

  useEffect(() => {
    if (!open) {
      return;
    }
    const id = window.requestAnimationFrame(() => {
      iframeRef.current?.contentWindow?.dispatchEvent(new Event("resize"));
    });
    return () => window.cancelAnimationFrame(id);
  }, [open, panelSizePx, resolvedLayout]);

  const setFocal = (key: "fx" | "fy", value: string) => {
    if (lockFocal[key]) {
      return;
    }
    setIntrinsics((prev) => ({ ...prev, [key]: value }));
    markDirty();
  };

  const setDistort = (key: string, value: string) => {
    if (!distortionEditable) {
      return;
    }
    setDistortion((prev) => ({ ...prev, [key]: value }));
    markDirty();
  };

  const setResolution = (dim: "width" | "height", value: string) => {
    const nextW = dim === "width" ? value : width;
    const nextH = dim === "height" ? value : height;
    if (dim === "width") {
      setWidth(value);
    } else {
      setHeight(value);
    }
    const w = parseNum(nextW);
    const h = parseNum(nextH);
    setIntrinsics((prev) => ({
      ...prev,
      cx: w !== undefined ? String(w / 2) : prev.cx,
      cy: h !== undefined ? String(h / 2) : prev.cy,
    }));
    markDirty();
  };

  const submit = async (e?: FormEvent) => {
    e?.preventDefault();
    setBusy(true);
    setError(null);
    const payload: Record<string, unknown> = {
      name: name.trim(),
      sensor_id: sensorIdEdit.trim() || sensorId,
      scene: sceneId,
      intrinsics: {
        fx: parseNum(intrinsics.fx) ?? 0,
        fy: parseNum(intrinsics.fy) ?? 0,
        cx: parseNum(intrinsics.cx) ?? 0,
        cy: parseNum(intrinsics.cy) ?? 0,
      },
      distortion: {
        k1: parseNum(distortion.k1) ?? 0,
        k2: parseNum(distortion.k2) ?? 0,
        p1: parseNum(distortion.p1) ?? 0,
        p2: parseNum(distortion.p2) ?? 0,
        k3: parseNum(distortion.k3) ?? 0,
      },
    };
    const w = parseNum(width);
    const h = parseNum(height);
    payload.pose_locked = poseLocked;
    if (w !== undefined && h !== undefined) {
      payload.resolution = { width: w, height: h };
    }
    if (hasAdvanced) {
      payload.cv_subsystem = cvSubsystem;
      payload.undistort = undistort;
      payload.modelconfig = modelconfig.trim() || null;
      payload.detection_labels = detectionLabels;
      // Only submit redacted-sensitive pipeline fields when loaded or user-edited.
      // Omitting them preserves stored values when GET redacted camera_pipeline.
      if (k8sPipelineDirty || k8sPipelineKnown) {
        payload.use_camera_pipeline = useCameraPipeline;
        payload.command = command;
        payload.camerachain = camerachain;
        payload.camera_pipeline = cameraPipeline;
      }
    }
    try {
      const frame = iframeRef.current;
      if (frame?.contentWindow) {
        const pose = await requestIframePose(frame);
        if (pose.error && !pose.empty) {
          setError(pose.error);
          setBusy(false);
          return;
        }
        if (
          !pose.empty &&
          pose.transform_type &&
          Array.isArray(pose.transforms)
        ) {
          payload.transform_type = pose.transform_type;
          payload.transforms = pose.transforms;
        }
      }
      await api.updateCamera(authToken, sensorId, payload);
      if (pipelineState?.enabled && pipeline !== initialPipeline) {
        try {
          const result = await api.setCameraPipeline(
            authToken,
            sensorIdEdit.trim() || sensorId,
            pipeline === "" ? null : Number(pipeline),
          );
          result.warnings.forEach((w) => toast.show(w, "info"));
          setPipelineState(result);
          setInitialPipeline(pipeline);
        } catch (err) {
          toast.show(
            `Camera saved, but the pipeline was not applied: ${(err as RestError).message}`,
            "bad",
          );
        }
      }
      toast.show("Camera saved", "ok");
      setDirty(false);
      onSaved();
      onClose();
    } catch (err) {
      setError((err as RestError).message || "Save failed");
    } finally {
      setBusy(false);
    }
  };

  const formBody = (
    <form
      id="ss-cam-calibrate-form"
      className="ss-workspace-panel-form"
      onSubmit={submit}
    >
      {error ? <p className="ss-workspace-panel-error">{error}</p> : null}
      {busy && !loaded ? (
        <p className="ss-workspace-panel-hint">Loading camera…</p>
      ) : null}

      <FormSection
        id="ss-cam-cal-identity"
        title="Identity"
        description="Camera name and pipeline id."
      >
        <TextField
          id="ss-cam-cal-name"
          label="Name"
          value={name}
          onChange={(ev) => {
            setName(ev.target.value);
            markDirty();
          }}
          required
          disabled={busy}
        />
        <TextField
          id="ss-cam-cal-sensor-id"
          label="Camera ID"
          value={sensorIdEdit}
          onChange={(ev) => {
            setSensorIdEdit(ev.target.value);
            markDirty();
          }}
          disabled={busy}
        />
        <TextField
          id="ss-cam-cal-scene"
          label="Scene"
          value={sceneId}
          readOnly
          disabled
        />
      </FormSection>

      <FormSection
        id="ss-cam-cal-pose"
        title="Pose"
        description="When locked, live MQTT extrinsics and optics are ignored and stored calibration is used."
      >
        <div className="ss-cal-focal-lock">
          <input
            type="checkbox"
            id="ss-cam-cal-pose-locked"
            checked={poseLocked}
            disabled={busy}
            onChange={(ev) => {
              setPoseLocked(ev.target.checked);
              markDirty();
            }}
          />
          <label htmlFor="ss-cam-cal-pose-locked">Pose locked</label>
        </div>
        {poseOrigin ? (
          <p className="ss-workspace-panel-hint" id="ss-cam-cal-pose-origin">
            Calibration origin: {poseOrigin}
          </p>
        ) : null}
      </FormSection>

      <FormSection
        id="ss-cam-cal-intrinsics"
        title="Intrinsics"
        description="Lock fx and fy independently when a focal length is known so calibration treats it as a constraint. Unlock to estimate them (6+ point pairs). cx and cy follow resolution."
        className="ss-form-section--columns"
      >
        {(["fx", "fy"] as const).map((axis) => (
          <div className="ss-cal-focal-lock" key={`lock-${axis}`}>
            <input
              type="checkbox"
              id={`ss-cam-cal-lock-${axis}`}
              checked={lockFocal[axis]}
              disabled={busy}
              onChange={(ev) => {
                setLockFocal((prev) => ({
                  ...prev,
                  [axis]: ev.target.checked,
                }));
                markDirty();
              }}
            />
            <label htmlFor={`ss-cam-cal-lock-${axis}`}>
              Lock {axis} (known focal length)
            </label>
          </div>
        ))}
        {(["fx", "fy"] as const).map((axis) => (
          <TextField
            key={axis}
            id={`ss-cam-cal-${axis}`}
            label={axis}
            inputMode="decimal"
            value={intrinsics[axis]}
            onChange={(ev) => setFocal(axis, ev.target.value)}
            disabled={busy || lockFocal[axis]}
            readOnly={lockFocal[axis]}
            title={
              lockFocal[axis]
                ? `Unlock ${axis} to edit or estimate focal length`
                : `Focal length ${axis === "fx" ? "x" : "y"}`
            }
          />
        ))}
        <TextField
          id="ss-cam-cal-cx"
          label="cx"
          inputMode="decimal"
          value={intrinsics.cx}
          readOnly
          disabled
          title="Principal point x (derived from frame width)"
        />
        <TextField
          id="ss-cam-cal-cy"
          label="cy"
          inputMode="decimal"
          value={intrinsics.cy}
          readOnly
          disabled
          title="Principal point y (derived from frame height)"
        />
      </FormSection>

      <FormSection
        id="ss-cam-cal-distortion"
        title="Distortion"
        description={
          distortionEditable
            ? "Radial and tangential coefficients."
            : "Distortion is read-only on Docker deploys (matches Manager form)."
        }
        className="ss-form-section--columns"
      >
        {(["k1", "k2", "p1", "p2", "k3"] as const).map((key) => (
          <TextField
            key={key}
            id={`ss-cam-cal-d-${key}`}
            label={key}
            inputMode="decimal"
            value={distortion[key]}
            onChange={(ev) => setDistort(key, ev.target.value)}
            disabled={busy || !distortionEditable}
            readOnly={!distortionEditable}
          />
        ))}
      </FormSection>

      <FormSection
        id="ss-cam-cal-resolution"
        title="Resolution"
        description="Frame size in pixels. Changing size updates cx/cy to the image center."
        className="ss-form-section--columns"
      >
        <TextField
          id="ss-cam-cal-width"
          label="Width"
          inputMode="numeric"
          value={width}
          onChange={(ev) => setResolution("width", ev.target.value)}
          disabled={busy}
        />
        <TextField
          id="ss-cam-cal-height"
          label="Height"
          inputMode="numeric"
          value={height}
          onChange={(ev) => setResolution("height", ev.target.value)}
          disabled={busy}
        />
      </FormSection>

      {pipelineState ? (
        <FormSection
          id="ss-cam-cal-dlsps"
          title="DLSPS pipeline"
          description="Selecting a library pipeline starts it on DL Streamer Pipeline Server for this camera."
          collapsible
          defaultOpen={Boolean(pipeline || pipelineState.dlspsInstanceId)}
        >
          <SelectField
            id="ss-cam-cal-pipeline-select"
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
            <p
              className="ss-workspace-panel-hint"
              id="pipeline-mlops-flow-disabled"
            >
              {pipelineState.disabledHint}
            </p>
          ) : null}
          {pipelineState.dlspsInstanceId ? (
            <p
              className="ss-workspace-panel-hint"
              id="ss-cam-cal-dlsps-instance"
            >
              DLSPS instance: {pipelineState.dlspsInstanceId}
            </p>
          ) : null}
          {pipelineState.status ? (
            <p className="ss-workspace-panel-hint" id="ss-cam-cal-dlsps-status">
              DLSPS state: {pipelineState.status}
            </p>
          ) : null}
          {pipelineState.message ? (
            <p
              className="ss-workspace-panel-hint"
              id="ss-cam-cal-dlsps-message"
            >
              {pipelineState.message}
            </p>
          ) : null}
        </FormSection>
      ) : null}

      {hasAdvanced ? (
        <FormSection
          id="ss-cam-cal-advanced"
          title="Advanced"
          description="Kubernetes camera source, model chain, and custom pipeline (superuser-visible fields)."
          collapsible
          defaultOpen={useCameraPipeline || Boolean(command || camerachain)}
        >
          <TextField
            id="ss-cam-cal-command"
            label="Camera (video source)"
            value={command}
            onChange={(ev) => {
              setCommand(ev.target.value);
              markK8sPipelineDirty();
            }}
            disabled={busy || !k8sPipelineKnown}
            title={
              !k8sPipelineKnown
                ? "Source command is only available to superusers"
                : undefined
            }
          />
          <TextField
            id="ss-cam-cal-camerachain"
            label="Camera chain"
            value={camerachain}
            onChange={(ev) => {
              setCamerachain(ev.target.value);
              markK8sPipelineDirty();
            }}
            disabled={busy || !k8sPipelineKnown}
          />
          <SelectField
            id="ss-cam-cal-cv"
            label="Decode device"
            value={cvSubsystem}
            onChange={(ev) => {
              setCvSubsystem(ev.target.value);
              markDirty();
            }}
            disabled={busy}
          >
            <option value="AUTO">AUTO</option>
            <option value="GPU">GPU</option>
            <option value="CPU">CPU</option>
          </SelectField>
          <SelectField
            id="ss-cam-cal-undistort"
            label="Undistort"
            value={undistort ? "true" : "false"}
            onChange={(ev) => {
              setUndistort(ev.target.value === "true");
              markDirty();
            }}
            disabled
            title="Undistort is disabled until DLSPS supports cameraundistort"
          >
            <option value="false">No</option>
            <option value="true">Yes</option>
          </SelectField>
          <TextField
            id="ss-cam-cal-modelconfig"
            label="Model config"
            value={modelconfig}
            onChange={(ev) => {
              setModelconfig(ev.target.value);
              markDirty();
            }}
            disabled={busy}
          />
          <div className="ss-text-field">
            <label
              className="ss-text-field-label"
              htmlFor="ss-cam-cal-detection-labels"
            >
              Detection labels
            </label>
            <div className="ss-text-field-control">
              <textarea
                id="ss-cam-cal-detection-labels"
                rows={4}
                value={detectionLabels}
                disabled={busy}
                placeholder={"car\npedestrian\ntrolley"}
                onChange={(ev) => {
                  setDetectionLabels(ev.target.value);
                  markDirty();
                }}
              />
            </div>
          </div>
          <SelectField
            id="ss-cam-cal-use-pipeline"
            label="Use camera pipeline"
            value={useCameraPipeline ? "true" : "false"}
            onChange={(ev) => {
              setUseCameraPipeline(ev.target.value === "true");
              markK8sPipelineDirty();
            }}
            disabled={busy || !k8sPipelineKnown}
            title={
              !k8sPipelineKnown
                ? "Leave unchanged to keep the stored custom pipeline"
                : undefined
            }
          >
            <option value="false">No</option>
            <option value="true">Yes</option>
          </SelectField>
          <div className="ss-text-field">
            <label
              className="ss-text-field-label"
              htmlFor="ss-cam-cal-camera-pipeline"
            >
              Camera pipeline
            </label>
            <div className="ss-text-field-control">
              <textarea
                id="ss-cam-cal-camera-pipeline"
                rows={6}
                value={cameraPipeline}
                disabled={busy || !useCameraPipeline || !k8sPipelineKnown}
                placeholder="Custom GStreamer / DLSPS pipeline string"
                onChange={(ev) => {
                  setCameraPipeline(ev.target.value);
                  markK8sPipelineDirty();
                }}
              />
            </div>
            {!k8sPipelineKnown ? (
              <p className="ss-workspace-panel-hint">
                Custom pipeline text is redacted for this session; leave
                unchanged to keep the stored value.
              </p>
            ) : null}
          </div>
        </FormSection>
      ) : null}
    </form>
  );

  return (
    <WorkspacePanel
      open={open}
      title="Calibrate camera"
      layout="bleed"
      dirty={dirty}
      leaveTitle="Leave calibration?"
      leaveBody="You may have unsaved calibration changes. Leave without saving?"
      onClose={onClose}
      actions={
        <>
          <PanelLayoutToggle
            layoutMode={layoutMode}
            onChange={setCalLayoutMode}
          />
          <Button
            variant="primary"
            disabled={busy || !loaded || !dirty}
            form="ss-cam-calibrate-form"
            type="submit"
            title={dirty ? "Save changes" : "No unsaved changes"}
            className={dirty ? "ss-btn--dirty" : undefined}
          >
            {busy ? "Saving…" : dirty ? "Save" : "Saved"}
          </Button>
        </>
      }
    >
      <div
        className={`ss-cal-workspace ss-cal-workspace--${resolvedLayout}`}
        data-cal-layout={resolvedLayout}
        data-cal-layout-mode={layoutMode}
        style={{ "--ss-panel-size": `${panelSizePx}px` } as CSSProperties}
      >
        <div className="ss-cal-workspace-main ss-workspace-cal-preview">
          <div className="ss-workspace-cal-preview-meta">
            <h3 className="ss-form-section-title">Calibration workspace</h3>
            <p className="ss-workspace-panel-hint" style={{ marginBottom: 0 }}>
              Live camera view and 3D scene map. Double-click to add points,
              drag to move them, scroll to zoom, and right-click to delete.
              Orbit the scene with click-drag.
            </p>
          </div>
          {cameraPk ? (
            <div className="ss-workspace-cal-preview-frame">
              <iframe
                ref={iframeRef}
                title="Point calibrator"
                src={`/cam/calibrate/${cameraPk}?embed=1`}
                onLoad={() => setIframeReady(true)}
              />
            </div>
          ) : (
            <p className="ss-workspace-panel-hint">
              Camera primary key is missing; the 3D calibrator cannot load.
            </p>
          )}
        </div>
        <WorkspaceSplitter
          layout={resolvedLayout}
          panelSizePx={panelSizePx}
          onResize={setPanelSizePx}
        />
        <aside className="ss-cal-workspace-aside">{formBody}</aside>
      </div>
    </WorkspacePanel>
  );
}
