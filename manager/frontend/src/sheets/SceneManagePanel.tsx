// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useState, type ChangeEvent, type FormEvent } from "react";
import { Drawer } from "../components/Drawer";
import { FormSection } from "../components/FormSection";
import { TextField } from "../components/TextField";
import { SelectField } from "../components/SelectField";
import { Button } from "../components/Button";
import { FormShell } from "../components/FormShell";
import { api, type RestError } from "../lib/rest";
import { useAppToast } from "../components/ToastProvider";
import {
  checkMappingServiceAvailable,
  GlbAppliedError,
  pollMeshStatus,
  startMeshGeneration,
} from "../lib/meshGeneration";
import { GlbLayersSection } from "./GlbLayersSection";
import {
  appendGeospatialSceneFields,
  fetchGeospatialMapFile,
  formChoiceBool,
} from "../lib/geospatialSceneForm";
import { GeospatialMapPicker } from "./GeospatialMapPicker";
import type { GeospatialApplyResult } from "../lib/geospatialLoader";

type Props = {
  open: boolean;
  sceneId: string;
  authToken: string;
  onClose: () => void;
  onSaved: () => void;
};

type Vec3 = [string, string, string];

const FORM_ID = "ss-scene-manage-form";

const CALIBRATION_OPTIONS = [
  { value: "Manual", label: "Manual" },
  { value: "AprilTag", label: "AprilTag" },
  { value: "Markerless", label: "Markerless" },
];

function str(v: unknown, fallback = ""): string {
  if (v == null) {
    return fallback;
  }
  return String(v);
}

function boolStr(v: unknown, fallback: "true" | "false"): "true" | "false" {
  if (v === true || v === "true" || v === "True") {
    return "true";
  }
  if (v === false || v === "false" || v === "False") {
    return "false";
  }
  return fallback;
}

function vec3From(
  arr: unknown,
  fallback: [number, number, number],
  flat?: { x?: unknown; y?: unknown; z?: unknown },
): Vec3 {
  if (Array.isArray(arr) && arr.length >= 3) {
    return [
      str(arr[0], String(fallback[0])),
      str(arr[1], String(fallback[1])),
      str(arr[2], String(fallback[2])),
    ];
  }
  if (flat) {
    return [
      str(flat.x, String(fallback[0])),
      str(flat.y, String(fallback[1])),
      str(flat.z, String(fallback[2])),
    ];
  }
  return [String(fallback[0]), String(fallback[1]), String(fallback[2])];
}

function parseVec3(v: Vec3): [number, number, number] {
  // Preserve zeros (Number(x) || 0 would also keep 0, but be explicit).
  return [
    Number.isFinite(Number(v[0])) ? Number(v[0]) : 0,
    Number.isFinite(Number(v[1])) ? Number(v[1]) : 0,
    Number.isFinite(Number(v[2])) ? Number(v[2]) : 0,
  ];
}

function cornersToText(v: unknown): string {
  if (v == null) {
    return "";
  }
  if (typeof v === "string") {
    return v;
  }
  try {
    return JSON.stringify(v, null, 2);
  } catch {
    return "";
  }
}

function parseCorners(text: string): unknown | null {
  const trimmed = text.trim();
  if (!trimmed) {
    return null;
  }
  return JSON.parse(trimmed) as unknown;
}

function mapTypeFromQuery(): string | null {
  if (typeof window === "undefined") {
    return null;
  }
  const map = new URLSearchParams(window.location.search).get("map");
  if (map === "geospatial_map" || map === "map_upload") {
    return map;
  }
  return null;
}

export function SceneManagePanel({
  open,
  sceneId,
  authToken,
  onClose,
  onSaved,
}: Props) {
  const toast = useAppToast();
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [name, setName] = useState("");
  const [mapType, setMapType] = useState("map_upload");
  const [scale, setScale] = useState("100");
  const [mapFile, setMapFile] = useState<File | null>(null);
  const [mapSnapshotName, setMapSnapshotName] = useState<string | null>(null);
  const [geoPickerOpen, setGeoPickerOpen] = useState(false);

  const [useTracker, setUseTracker] = useState<"true" | "false">("true");
  const [regulatedRate, setRegulatedRate] = useState("30");
  const [externalUpdateRate, setExternalUpdateRate] = useState("30");

  const [outputLla, setOutputLla] = useState<"true" | "false">("false");
  const [mapCornersLla, setMapCornersLla] = useState("");
  const [geospatialProvider, setGeospatialProvider] = useState("google");
  const [mapZoom, setMapZoom] = useState("15");
  const [mapCenterLat, setMapCenterLat] = useState("");
  const [mapCenterLng, setMapCenterLng] = useState("");
  const [mapBearing, setMapBearing] = useState("0");

  const [meshTranslation, setMeshTranslation] = useState<Vec3>(["0", "0", "0"]);
  const [meshRotation, setMeshRotation] = useState<Vec3>(["0", "0", "0"]);
  const [meshScale, setMeshScale] = useState<Vec3>(["1", "1", "1"]);
  /** True only when the user edits mesh pose fields this session. */
  const [meshDirty, setMeshDirty] = useState(false);

  const [cameraCalibration, setCameraCalibration] = useState("Manual");
  const [apriltagSize, setApriltagSize] = useState("0.162");
  const [numberOfLocalizations, setNumberOfLocalizations] = useState("50");
  const [globalFeature, setGlobalFeature] = useState("netvlad");
  const [localFeature, setLocalFeature] = useState('{"sift": {}}');
  const [matcher, setMatcher] = useState('{"NN-ratio": {}}');
  const [polycamFile, setPolycamFile] = useState<File | null>(null);
  const [minimumNumberOfMatches, setMinimumNumberOfMatches] = useState("20");
  const [inlierThreshold, setInlierThreshold] = useState("0.5");

  const [meshAvailable, setMeshAvailable] = useState(false);
  const [meshBusy, setMeshBusy] = useState(false);

  const markDirty = () => setDirty(true);

  const poseNonDefault =
    meshTranslation.join(",") !== "0,0,0" ||
    meshRotation.join(",") !== "0,0,0" ||
    meshScale.join(",") !== "1,1,1";
  const geoRelevant =
    mapType === "geospatial_map" ||
    outputLla === "true" ||
    Boolean(mapCornersLla.trim()) ||
    Boolean(mapCenterLat.trim()) ||
    Boolean(mapCenterLng.trim());
  const geoError =
    Boolean(error) &&
    /corner|lla|geo|map.?center|bearing|provider/i.test(error || "");
  const poseError =
    Boolean(error) &&
    /translation|rotation|mesh|pose|scale_[xyz]/i.test(error || "");
  const autoCalError =
    Boolean(error) &&
    /calibration|apriltag|localization|feature|inlier|match/i.test(error || "");

  const sectionKey = loading ? "loading" : "ready";

  useEffect(() => {
    if (!open) {
      return;
    }
    let cancelled = false;
    checkMappingServiceAvailable(authToken).then((ok) => {
      if (!cancelled) {
        setMeshAvailable(ok);
      }
    });
    const timer = window.setInterval(() => {
      checkMappingServiceAvailable(authToken).then((ok) => {
        if (!cancelled) {
          setMeshAvailable(ok);
        }
      });
    }, 30000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [open, authToken]);

  const runGenerateMesh = async () => {
    setMeshBusy(true);
    setError(null);
    try {
      let requestId: string;
      try {
        requestId = await startMeshGeneration(authToken, sceneId);
      } catch (err) {
        if (!(err instanceof GlbAppliedError)) throw err;
        if (!window.confirm(`${err.message} Replace it with the generated mesh?`)) {
          return;
        }
        requestId = await startMeshGeneration(authToken, sceneId, true);
      }
      const statusResult = await pollMeshStatus(authToken, sceneId, requestId);
      const unanchored = statusResult.unanchored_cameras?.filter(Boolean) ?? [];
      if (unanchored.length) {
        toast.show(
          `Mesh generated — map updated. Warning: these cameras had no prior calibration and were placed automatically — review before relying on them: ${unanchored.join(", ")}`,
          "info",
          { timeoutMs: 12000 },
        );
      } else {
        toast.show("Mesh generated — map updated", "ok");
      }
      onSaved();
    } catch (err) {
      setError((err as Error).message || "Mesh generation failed");
    } finally {
      setMeshBusy(false);
    }
  };

  useEffect(() => {
    if (!open || !sceneId) {
      return;
    }
    let cancelled = false;
    setError(null);
    setDirty(false);
    setMeshDirty(false);
    setMapFile(null);
    setPolycamFile(null);
    setLoading(true);
    setBusy(true);
    api
      .getScene(authToken, sceneId)
      .then((s) => {
        if (cancelled) {
          return;
        }
        setName(str(s.name));
        const queryMap = mapTypeFromQuery();
        setMapType(queryMap || str(s.map_type, "map_upload"));
        if (queryMap) {
          setDirty(true);
        }
        setScale(s.scale != null ? str(s.scale) : "100");
        setMapFile(null);
        setMapSnapshotName(null);
        setGeoPickerOpen(false);
        setUseTracker(boolStr(s.use_tracker, "true"));
        setRegulatedRate(
          s.regulated_rate != null ? str(s.regulated_rate) : "30",
        );
        setExternalUpdateRate(
          s.external_update_rate != null ? str(s.external_update_rate) : "30",
        );
        setOutputLla(boolStr(s.output_lla, "false"));
        setMapCornersLla(cornersToText(s.map_corners_lla));
        setGeospatialProvider(str(s.geospatial_provider, "google"));
        setMapZoom(s.map_zoom != null ? str(s.map_zoom) : "15");
        setMapCenterLat(s.map_center_lat != null ? str(s.map_center_lat) : "");
        setMapCenterLng(s.map_center_lng != null ? str(s.map_center_lng) : "");
        setMapBearing(s.map_bearing != null ? str(s.map_bearing) : "0");
        setMeshTranslation(
          vec3From(s.mesh_translation, [0, 0, 0], {
            x: s.translation_x,
            y: s.translation_y,
            z: s.translation_z,
          }),
        );
        setMeshRotation(
          vec3From(s.mesh_rotation, [0, 0, 0], {
            x: s.rotation_x,
            y: s.rotation_y,
            z: s.rotation_z,
          }),
        );
        setMeshScale(
          vec3From(s.mesh_scale, [1, 1, 1], {
            x: s.scale_x,
            y: s.scale_y,
            z: s.scale_z,
          }),
        );
        setMeshDirty(false);
        setCameraCalibration(str(s.camera_calibration, "Manual"));
        setApriltagSize(
          s.apriltag_size != null ? str(s.apriltag_size) : "0.162",
        );
        setNumberOfLocalizations(
          s.number_of_localizations != null
            ? str(s.number_of_localizations)
            : "50",
        );
        setGlobalFeature(str(s.global_feature, "netvlad"));
        setLocalFeature(
          s.local_feature != null
            ? cornersToText(s.local_feature) || '{"sift": {}}'
            : '{"sift": {}}',
        );
        setMatcher(
          s.matcher != null
            ? cornersToText(s.matcher) || '{"NN-ratio": {}}'
            : '{"NN-ratio": {}}',
        );
        setMinimumNumberOfMatches(
          s.minimum_number_of_matches != null
            ? str(s.minimum_number_of_matches)
            : "20",
        );
        setInlierThreshold(
          s.inlier_threshold != null ? str(s.inlier_threshold) : "0.5",
        );
        setDirty(false);
      })
      .catch((e: RestError) => {
        if (!cancelled) {
          setError(e.message || "Failed to load scene");
        }
      })
      .finally(() => {
        if (!cancelled) {
          setLoading(false);
          setBusy(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [open, sceneId, authToken]);

  const setVec =
    (setter: (v: Vec3) => void, current: Vec3, index: 0 | 1 | 2) =>
    (ev: ChangeEvent<HTMLInputElement>) => {
      const next: Vec3 = [...current];
      next[index] = ev.target.value;
      setter(next);
      markDirty();
    };

  const setMeshVec =
    (setter: (v: Vec3) => void, current: Vec3, index: 0 | 1 | 2) =>
    (ev: ChangeEvent<HTMLInputElement>) => {
      setVec(setter, current, index)(ev);
      setMeshDirty(true);
    };

  const applyMeshFromScene = (s: Record<string, unknown>) => {
    setMeshTranslation(
      vec3From(s.mesh_translation, [0, 0, 0], {
        x: s.translation_x,
        y: s.translation_y,
        z: s.translation_z,
      }),
    );
    setMeshRotation(
      vec3From(s.mesh_rotation, [0, 0, 0], {
        x: s.rotation_x,
        y: s.rotation_y,
        z: s.rotation_z,
      }),
    );
    setMeshScale(
      vec3From(s.mesh_scale, [1, 1, 1], {
        x: s.scale_x,
        y: s.scale_y,
        z: s.scale_z,
      }),
    );
  };

  const buildJsonBody = (): Record<string, unknown> => {
    const body: Record<string, unknown> = {
      name: name.trim(),
      map_type: mapType,
      scale: scale.trim() ? Number(scale) : null,
      use_tracker: useTracker === "true",
      regulated_rate: regulatedRate.trim() ? Number(regulatedRate) : null,
      external_update_rate: externalUpdateRate.trim()
        ? Number(externalUpdateRate)
        : null,
      output_lla: outputLla === "true",
      geospatial_provider: geospatialProvider,
      map_zoom: mapZoom.trim() ? Number(mapZoom) : null,
      map_bearing: mapBearing.trim() ? Number(mapBearing) : null,
      mesh_translation: parseVec3(meshTranslation),
      mesh_rotation: parseVec3(meshRotation),
      mesh_scale: parseVec3(meshScale),
      camera_calibration: cameraCalibration,
      apriltag_size: apriltagSize.trim() ? Number(apriltagSize) : null,
      number_of_localizations: numberOfLocalizations.trim()
        ? Number(numberOfLocalizations)
        : null,
      global_feature: globalFeature.trim(),
      local_feature: localFeature.trim()
        ? (JSON.parse(localFeature) as unknown)
        : null,
      matcher: matcher.trim() ? (JSON.parse(matcher) as unknown) : null,
      minimum_number_of_matches: minimumNumberOfMatches.trim()
        ? Number(minimumNumberOfMatches)
        : null,
      inlier_threshold: inlierThreshold.trim() ? Number(inlierThreshold) : null,
      // Explicit null clears geospatial fields on partial update (omit keeps old values).
      map_center_lat: mapCenterLat.trim() ? Number(mapCenterLat) : null,
      map_center_lng: mapCenterLng.trim() ? Number(mapCenterLng) : null,
      map_corners_lla: mapCornersLla.trim()
        ? parseCorners(mapCornersLla)
        : null,
    };
    return body;
  };

  const buildFormData = (): FormData => {
    const form = new FormData();
    form.append("name", name.trim());
    form.append("map_type", mapType);
    if (scale.trim()) {
      form.append("scale", scale.trim());
    }
    form.append("use_tracker", formChoiceBool(useTracker));
    if (regulatedRate.trim()) {
      form.append("regulated_rate", regulatedRate.trim());
    }
    if (externalUpdateRate.trim()) {
      form.append("external_update_rate", externalUpdateRate.trim());
    }
    form.append("output_lla", formChoiceBool(outputLla));
    // Empty string clears corners/center on multipart partial updates.
    form.append("map_corners_lla", mapCornersLla.trim());
    form.append("geospatial_provider", geospatialProvider);
    if (mapZoom.trim()) {
      form.append("map_zoom", mapZoom.trim());
    }
    form.append("map_center_lat", mapCenterLat.trim());
    form.append("map_center_lng", mapCenterLng.trim());
    if (mapBearing.trim()) {
      form.append("map_bearing", mapBearing.trim());
    }
    form.append("camera_calibration", cameraCalibration);
    if (apriltagSize.trim()) {
      form.append("apriltag_size", apriltagSize.trim());
    }
    if (numberOfLocalizations.trim()) {
      form.append("number_of_localizations", numberOfLocalizations.trim());
    }
    form.append("global_feature", globalFeature.trim());
    if (localFeature.trim()) {
      form.append("local_feature", localFeature.trim());
    }
    if (matcher.trim()) {
      form.append("matcher", matcher.trim());
    }
    if (minimumNumberOfMatches.trim()) {
      form.append("minimum_number_of_matches", minimumNumberOfMatches.trim());
    }
    if (inlierThreshold.trim()) {
      form.append("inlier_threshold", inlierThreshold.trim());
    }
    if (mapFile) {
      form.append("map", mapFile);
    }
    if (polycamFile) {
      form.append("polycam_data", polycamFile);
    }
    return form;
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      if (mapCornersLla.trim()) {
        parseCorners(mapCornersLla);
      }
      if (localFeature.trim()) {
        JSON.parse(localFeature);
      }
      if (matcher.trim()) {
        JSON.parse(matcher);
      }
      if (mapFile || polycamFile) {
        // Multipart upload auto-aligns .glb/.ply and builds the 2D thumbnail.
        // Do not follow with stale mesh_* from the form — that overwrote the
        // aligned pose with zeros and regenerated a broken top-down view.
        const saved = (await api.updateScene(
          authToken,
          sceneId,
          buildFormData(),
        )) as Record<string, unknown>;
        if (meshDirty) {
          await api.updateSceneJson(authToken, sceneId, {
            name: name.trim(),
            mesh_translation: parseVec3(meshTranslation),
            mesh_rotation: parseVec3(meshRotation),
            mesh_scale: parseVec3(meshScale),
          });
        } else {
          applyMeshFromScene(saved);
        }
      } else {
        await api.updateSceneJson(authToken, sceneId, buildJsonBody());
      }
      toast.show("Scene saved", "ok");
      setDirty(false);
      setMeshDirty(false);
      onSaved();
      onClose();
    } catch (err) {
      const re = err as RestError & { message?: string };
      if (err instanceof SyntaxError) {
        setError(
          "JSON fields must be valid (corners / local feature / matcher)",
        );
      } else {
        setError(re.message || "Save failed");
      }
    } finally {
      setBusy(false);
    }
  };

  /** Mirror the GLB-owned scene fields after a layer write, keeping unsaved edits to the other fields. */
  const refreshGlbSceneFields = async () => {
    const s = await api.getScene(authToken, sceneId);
    setScale(s.scale != null ? str(s.scale) : "100");
    setMapCornersLla(cornersToText(s.map_corners_lla));
    setMeshTranslation(
      vec3From(s.mesh_translation, [0, 0, 0], {
        x: s.translation_x,
        y: s.translation_y,
        z: s.translation_z,
      }),
    );
    setMeshRotation(
      vec3From(s.mesh_rotation, [0, 0, 0], {
        x: s.rotation_x,
        y: s.rotation_y,
        z: s.rotation_z,
      }),
    );
  };

  const applyGeospatialPosition = async (result: GeospatialApplyResult) => {
    setScale(result.scale || scale);
    setMapCornersLla(result.mapCornersLla);
    setOutputLla(result.outputLla);
    setGeospatialProvider(result.geospatialProvider);
    setMapZoom(result.mapZoom);
    setMapCenterLat(result.mapCenterLat);
    setMapCenterLng(result.mapCenterLng);
    setMapBearing(result.mapBearing);
    setMapType("geospatial_map");
    setMapSnapshotName(result.mapFilename);
    markDirty();

    setBusy(true);
    setError(null);
    try {
      const mapFileBlob = await fetchGeospatialMapFile(result);
      const form = new FormData();
      appendGeospatialSceneFields(form, result, {
        name: name.trim() || "Scene",
        mapFile: mapFileBlob,
      });
      await api.updateScene(authToken, sceneId, form);
      toast.show("Geospatial map positioned and saved", "ok");
      setDirty(false);
      onSaved();
    } catch (err) {
      const re = err as RestError & { message?: string };
      const msg = re.message || "Failed to save geospatial map";
      setError(msg);
      throw new Error(msg);
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <Drawer
        open={open}
        title="Edit Scene"
        wide
        dirty={dirty}
        onClose={onClose}
        actions={
          <>
            {meshAvailable ? (
              <Button
                variant="secondary"
                type="button"
                id="generate_mesh"
                disabled={busy || loading || meshBusy}
                onClick={() => void runGenerateMesh()}
                title="Generate 3D mesh from camera images using mapping service"
              >
                {meshBusy ? "Generating…" : "Generate Mesh"}
              </Button>
            ) : null}
            <Button
              variant="primary"
              type="submit"
              form={FORM_ID}
              disabled={busy || loading || !dirty || meshBusy}
              title={dirty ? "Save changes" : "No unsaved changes"}
              className={dirty ? "ss-btn--dirty" : undefined}
            >
              {busy && !loading ? "Saving…" : dirty ? "Save" : "Saved"}
            </Button>
          </>
        }
      >
        <FormShell
          id={FORM_ID}
          className="ss-drawer-form"
          error={error}
          hint={loading ? "Loading scene…" : null}
          busy={busy || loading}
          onSubmit={submit}
        >
          <FormSection
            id="ss-scene-manage-identity"
            title="Identity"
            description="How this scene appears in the gallery and navigation."
          >
            <TextField
              id="ss-scene-manage-name"
              label="Name"
              value={name}
              onChange={(ev) => {
                setName(ev.target.value);
                markDirty();
              }}
              required
              disabled={busy}
            />
          </FormSection>

          <FormSection
            id="ss-scene-manage-map"
            title="Map"
            description="Floor plan image or geospatial basemap and scene scale."
          >
            <SelectField
              id="ss-scene-manage-map-type"
              label="Map type"
              value={mapType}
              onChange={(ev) => {
                setMapType(ev.target.value);
                markDirty();
              }}
              disabled={busy}
            >
              <option value="map_upload">Upload Map</option>
              <option value="geospatial_map">Geospatial Map</option>
            </SelectField>
            <TextField
              id="ss-scene-manage-scale"
              label="Scale (px per meter)"
              value={scale}
              onChange={(ev) => {
                setScale(ev.target.value);
                markDirty();
              }}
              disabled={busy}
            />
            {mapType === "map_upload" ? (
              <div className="ss-text-field">
                <label
                  className="ss-text-field-label"
                  htmlFor="ss-scene-manage-map-file"
                >
                  Map file
                </label>
                <div className="ss-text-field-control">
                  <input
                    id="ss-scene-manage-map-file"
                    type="file"
                    accept="image/*,.pdf,.svg,.glb,.gltf,.ply,.zip,video/*"
                    disabled={busy}
                    onChange={(ev) => {
                      setMapFile(ev.target.files?.[0] || null);
                      setMapSnapshotName(null);
                      markDirty();
                    }}
                  />
                </div>
              </div>
            ) : (
              <div className="ss-text-field ss-form-section--span-2">
                <span className="ss-text-field-label">Geospatial basemap</span>
                <div
                  className="ss-text-field-control"
                  style={{
                    display: "flex",
                    flexWrap: "wrap",
                    gap: "0.5rem",
                    alignItems: "center",
                  }}
                >
                  <Button
                    type="button"
                    variant="primary"
                    disabled={busy || loading}
                    onClick={() => setGeoPickerOpen(true)}
                  >
                    Position map
                  </Button>
                  <span
                    className="ss-workspace-panel-hint"
                    style={{ margin: 0 }}
                  >
                    {mapSnapshotName
                      ? `Positioned: ${mapSnapshotName}`
                      : mapCornersLla.trim()
                        ? "Corners set — open the map to reposition"
                        : "Open a floating Mapbox / Google view to frame the scene"}
                  </span>
                </div>
              </div>
            )}
          </FormSection>

          <FormSection
            id="ss-scene-manage-tracking"
            title="Tracking"
            description="How often scene detections and external updates are published."
          >
            <SelectField
              id="ss-scene-manage-use-tracker"
              label="Use tracker"
              value={useTracker}
              onChange={(ev) => {
                setUseTracker(ev.target.value === "true" ? "true" : "false");
                markDirty();
              }}
              disabled={busy}
            >
              <option value="true">Yes</option>
              <option value="false">No</option>
            </SelectField>
            <TextField
              id="ss-scene-manage-regulated-rate"
              label="Regulate rate (Hz)"
              value={regulatedRate}
              onChange={(ev) => {
                setRegulatedRate(ev.target.value);
                markDirty();
              }}
              disabled={busy}
            />
            <TextField
              id="ss-scene-manage-external-rate"
              label="Max external update rate (Hz)"
              value={externalUpdateRate}
              onChange={(ev) => {
                setExternalUpdateRate(ev.target.value);
                markDirty();
              }}
              disabled={busy}
            />
          </FormSection>

          <FormSection
            key={`geo-${sectionKey}-${mapType}`}
            id="ss-scene-manage-geo"
            title="Geospatial settings"
            description="WGS84 corners and LLA output for Mapbox / Google Maps scenes."
            collapsible
            defaultOpen={!loading && geoRelevant}
            forceOpen={geoError}
            className="ss-form-section--columns"
          >
            <SelectField
              id="ss-scene-manage-output-lla"
              label="Output geospatial coordinates"
              value={outputLla}
              onChange={(ev) => {
                setOutputLla(ev.target.value === "true" ? "true" : "false");
                markDirty();
              }}
              disabled={busy}
            >
              <option value="true">Yes</option>
              <option value="false">No</option>
            </SelectField>
            <div className="ss-text-field ss-form-section--span-2">
              <label
                className="ss-text-field-label"
                htmlFor="ss-scene-manage-corners"
              >
                Map corners LLA (JSON)
              </label>
              <div className="ss-text-field-control">
                <textarea
                  id="ss-scene-manage-corners"
                  className="form-control ss-text-field-input"
                  rows={6}
                  value={mapCornersLla}
                  disabled={busy}
                  onChange={(ev) => {
                    setMapCornersLla(ev.target.value);
                    markDirty();
                  }}
                />
              </div>
            </div>
            <SelectField
              id="ss-scene-manage-geo-provider"
              label="Geospatial provider"
              value={geospatialProvider}
              onChange={(ev) => {
                setGeospatialProvider(ev.target.value);
                markDirty();
              }}
              disabled={busy}
            >
              <option value="google">Google Maps</option>
              <option value="mapbox">Mapbox</option>
            </SelectField>
            <TextField
              id="ss-scene-manage-map-zoom"
              label="Map zoom"
              value={mapZoom}
              onChange={(ev) => {
                setMapZoom(ev.target.value);
                markDirty();
              }}
              disabled={busy}
            />
            <TextField
              id="ss-scene-manage-map-lat"
              label="Map center latitude"
              value={mapCenterLat}
              onChange={(ev) => {
                setMapCenterLat(ev.target.value);
                markDirty();
              }}
              disabled={busy}
            />
            <TextField
              id="ss-scene-manage-map-lng"
              label="Map center longitude"
              value={mapCenterLng}
              onChange={(ev) => {
                setMapCenterLng(ev.target.value);
                markDirty();
              }}
              disabled={busy}
            />
            <TextField
              id="ss-scene-manage-map-bearing"
              label="Map bearing (degrees)"
              value={mapBearing}
              onChange={(ev) => {
                setMapBearing(ev.target.value);
                markDirty();
              }}
              disabled={busy}
            />
          </FormSection>

          <GlbLayersSection
            authToken={authToken}
            sceneId={sceneId}
            enabled={mapType === "geospatial_map"}
            center={
              mapCenterLat && mapCenterLng
                ? { lat: Number(mapCenterLat), lng: Number(mapCenterLng) }
                : null
            }
            onSceneChanged={refreshGlbSceneFields}
          />

          <FormSection
            key={`pose-${sectionKey}`}
            id="ss-scene-manage-pose"
            title="Pose"
            description="Translation, rotation, and scale applied to the scene map mesh (.glb)."
            collapsible
            defaultOpen={!loading && poseNonDefault}
            forceOpen={poseError}
            className="ss-form-section--columns"
          >
            <TextField
              id="ss-scene-manage-tx"
              label="Translation X (m)"
              value={meshTranslation[0]}
              onChange={setMeshVec(setMeshTranslation, meshTranslation, 0)}
              disabled={busy}
            />
            <TextField
              id="ss-scene-manage-ty"
              label="Translation Y (m)"
              value={meshTranslation[1]}
              onChange={setMeshVec(setMeshTranslation, meshTranslation, 1)}
              disabled={busy}
            />
            <TextField
              id="ss-scene-manage-tz"
              label="Translation Z (m)"
              value={meshTranslation[2]}
              onChange={setMeshVec(setMeshTranslation, meshTranslation, 2)}
              disabled={busy}
            />
            <TextField
              id="ss-scene-manage-rx"
              label="Rotation X (°)"
              value={meshRotation[0]}
              onChange={setMeshVec(setMeshRotation, meshRotation, 0)}
              disabled={busy}
            />
            <TextField
              id="ss-scene-manage-ry"
              label="Rotation Y (°)"
              value={meshRotation[1]}
              onChange={setMeshVec(setMeshRotation, meshRotation, 1)}
              disabled={busy}
            />
            <TextField
              id="ss-scene-manage-rz"
              label="Rotation Z (°)"
              value={meshRotation[2]}
              onChange={setMeshVec(setMeshRotation, meshRotation, 2)}
              disabled={busy}
            />
            <TextField
              id="ss-scene-manage-sx"
              label="Scale X"
              value={meshScale[0]}
              onChange={setMeshVec(setMeshScale, meshScale, 0)}
              disabled={busy}
            />
            <TextField
              id="ss-scene-manage-sy"
              label="Scale Y"
              value={meshScale[1]}
              onChange={setMeshVec(setMeshScale, meshScale, 1)}
              disabled={busy}
            />
            <TextField
              id="ss-scene-manage-sz"
              label="Scale Z"
              value={meshScale[2]}
              onChange={setMeshVec(setMeshScale, meshScale, 2)}
              disabled={busy}
            />
          </FormSection>

          <FormSection
            key={`autocal-${sectionKey}`}
            id="ss-scene-manage-autocal"
            title="Auto-calibration"
            description="Feature matching and marker settings for camera auto-calibration."
            collapsible
            defaultOpen={false}
            forceOpen={autoCalError}
          >
            <SelectField
              id="ss-scene-manage-cal-type"
              label="Calibration type"
              value={cameraCalibration}
              onChange={(ev) => {
                setCameraCalibration(ev.target.value);
                markDirty();
              }}
              disabled={busy}
            >
              {CALIBRATION_OPTIONS.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </SelectField>
            <TextField
              id="ss-scene-manage-apriltag"
              label="AprilTag size (m)"
              value={apriltagSize}
              onChange={(ev) => {
                setApriltagSize(ev.target.value);
                markDirty();
              }}
              disabled={busy}
            />
            <TextField
              id="ss-scene-manage-localizations"
              label="Number of localizations"
              value={numberOfLocalizations}
              onChange={(ev) => {
                setNumberOfLocalizations(ev.target.value);
                markDirty();
              }}
              disabled={busy}
            />
            <TextField
              id="ss-scene-manage-global-feature"
              label="Global feature matching"
              value={globalFeature}
              onChange={(ev) => {
                setGlobalFeature(ev.target.value);
                markDirty();
              }}
              disabled={busy}
            />
            <div className="ss-text-field">
              <label
                className="ss-text-field-label"
                htmlFor="ss-scene-manage-local-feature"
              >
                Local feature (JSON)
              </label>
              <div className="ss-text-field-control">
                <textarea
                  id="ss-scene-manage-local-feature"
                  rows={3}
                  value={localFeature}
                  disabled={busy}
                  onChange={(ev) => {
                    setLocalFeature(ev.target.value);
                    markDirty();
                  }}
                />
              </div>
            </div>
            <div className="ss-text-field">
              <label
                className="ss-text-field-label"
                htmlFor="ss-scene-manage-matcher"
              >
                Matcher (JSON)
              </label>
              <div className="ss-text-field-control">
                <textarea
                  id="ss-scene-manage-matcher"
                  rows={3}
                  value={matcher}
                  disabled={busy}
                  onChange={(ev) => {
                    setMatcher(ev.target.value);
                    markDirty();
                  }}
                />
              </div>
            </div>
            <div className="ss-text-field">
              <label
                className="ss-text-field-label"
                htmlFor="ss-scene-manage-polycam"
              >
                Polycam dataset (.zip)
              </label>
              <div className="ss-text-field-control">
                <input
                  id="ss-scene-manage-polycam"
                  type="file"
                  accept=".zip,application/zip"
                  disabled={busy}
                  onChange={(ev) => {
                    setPolycamFile(ev.target.files?.[0] || null);
                    markDirty();
                  }}
                />
              </div>
            </div>
            <TextField
              id="ss-scene-manage-min-matches"
              label="Minimum number of matches"
              value={minimumNumberOfMatches}
              onChange={(ev) => {
                setMinimumNumberOfMatches(ev.target.value);
                markDirty();
              }}
              disabled={busy}
            />
            <TextField
              id="ss-scene-manage-inlier"
              label="Inlier threshold"
              value={inlierThreshold}
              onChange={(ev) => {
                setInlierThreshold(ev.target.value);
                markDirty();
              }}
              disabled={busy}
            />
          </FormSection>
        </FormShell>
      </Drawer>
      <GeospatialMapPicker
        open={open && geoPickerOpen}
        provider={geospatialProvider}
        mapZoom={mapZoom}
        mapCenterLat={mapCenterLat}
        mapCenterLng={mapCenterLng}
        mapBearing={mapBearing}
        onClose={() => setGeoPickerOpen(false)}
        onApply={applyGeospatialPosition}
      />
    </>
  );
}
