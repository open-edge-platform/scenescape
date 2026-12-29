// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

export type SceneCameraBootstrap = {
  id: string;
  sensorId: string;
  name: string;
  calibrateHref: string;
  cmdTopic: string;
  deleteUrl: string | null;
  /** `ptz_calibration.calibration_version`; set only for PTZ cameras. */
  ptzCalibrationVersion?: string | null;
};

export type SceneSensorBootstrap = {
  id: string;
  sensorId: string;
  name: string;
  iconUrl: string | null;
  areaJson: string;
  calibrateHref: string;
  editHref: string;
  deleteUrl: string | null;
};

export type SceneChildBootstrap = {
  /** Viewport key: child scene UUID, remote_child_id, or link pk if neither exists. */
  id: string;
  name: string;
  childType: string;
  remoteChildId: string | null;
  detailUrl: string | null;
  thumbnailUrl: string | null;
  mapUrl: string | null;
  /** REST ManageThing uid (local: child scene UUID; remote: remote_child_id). */
  restUid: string;
  editHref: string;
  deleteUrl: string | null;
};

export type SceneDetailBootstrap = {
  scene: {
    id: string;
    name: string;
    scale: number | null;
    /** World coordinates (m) of the 2D map image's bottom-left corner. */
    mapOriginX?: number;
    mapOriginY?: number;
    /** Set when OSM ROI suggestions are unavailable (e.g. non-geospatial map, no API key). */
    osmRoiDisabledReason?: string | null;
    /** Handheld pairing URI + SVG QR; present for superusers only. */
    pairing?: { uri: string; svg: string } | null;
    mapUrl: string | null;
    thumbnailUrl: string | null;
    wssConnection?: string | null;
    georeferenced?: boolean;
    outputLla?: boolean;
  };
  cameras: SceneCameraBootstrap[];
  sensors: SceneSensorBootstrap[];
  children: SceneChildBootstrap[];
  regions: import("./roiTypes").RoiLoadJson[];
  tripwires: import("./roiTypes").TripwireLoadJson[];
  assetMarkColors: Record<string, string>;
  counts: {
    sensors: number;
    regions: number;
    tripwires: number;
    children: number;
  };
  urls: {
    scenesHome: string;
    camList?: string;
    sensorList?: string;
    sceneEdit: string | null;
    sceneDelete: string | null;
    camCreate: string | null;
  };
  deleteImpact?: {
    sensors: number;
    regions: number;
    tripwires: number;
  };
  /** Child overlay JSON strings for legacy `#id_child_*` hidden inputs. */
  childRoiJson?: string;
  childTripwireJson?: string;
  childSensorJson?: string;
  scenes?: {
    id: string;
    name: string;
    georeferenced?: boolean;
    mapUrl?: string | null;
  }[];
  authToken: string;
  isSuperuser: boolean;
  /**
   * Host IP/name for MQTT/WSS connect hints (not loopback when avoidable).
   * From request Host, SCENESCAPE_ALLOWED_HOSTS, or default-route IP.
   */
  brokerHost?: string;
  /** True when Manager runs in Kubernetes; advanced camera pipeline fields apply. */
  isKubernetes: boolean;
  appVersion: string | null;
  googleMapsApiKey?: string;
  mapboxApiKey?: string;
};

declare global {
  interface Window {
    ssSceneTelemetry?: {
      setSceneRate?: (hz: string) => void;
      setCameraRate?: (sensorId: string, text: string) => void;
      clearRates?: () => void;
    };
    fitSceneMapDisplay?: () => void;
    numberRois?: () => void;
    numberTripwires?: () => void;
    stringifyRois?: () => void;
    stringifyTripwires?: () => void;
    ssMqttClient?: {
      subscribe: (topic: string) => void;
      unsubscribe?: (topic: string) => void;
      publish: (topic: string, payload: string) => void;
      on: (ev: string, fn: (...args: unknown[]) => void) => void;
      removeListener?: (ev: string, fn: (...args: unknown[]) => void) => void;
      off?: (ev: string, fn: (...args: unknown[]) => void) => void;
      end?: (force?: boolean) => void;
      connected?: boolean;
    };
    ssAttachSceneMqttClient?: (
      client: NonNullable<Window["ssMqttClient"]>,
    ) => void;
    /** Subscribe child status/database topics after the first in-place child add. */
    ssEnsureChildMqttSubscriptions?: (force?: boolean) => boolean;
    ssRefreshSceneId?: () => string;
    ssReactOwnsMqtt?: boolean;
    ssReactOwnsCameraStrip?: boolean;
    ssPersistGeometry?: (
      options?: { preferHidden?: boolean; onlyRegionId?: string } | string[],
    ) => void | Promise<
      import("../lib/roiPersist").PersistGeometryResult | void
    >;
    ssRoiEditors?: {
      addRoi: (payload: {
        svgId: string;
        uuid: string;
        title?: string;
        volumetric?: boolean;
        height?: number;
        buffer_size?: number;
        roiType?: string;
        greenMin?: number;
        yellowMin?: number;
        redMin?: number;
        rangeMax?: number;
        topic?: string;
      }) => void;
      addTripwire: (payload: {
        svgId: string;
        uuid: string;
        title?: string;
        topic?: string;
      }) => void;
      hasRoi?: (svgId: string) => boolean;
      hasTripwire?: (svgId: string) => boolean;
    };
  }
}

export {};
