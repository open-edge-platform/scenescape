// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/**
 * Scene-detail MQTT subscribe + message routing for React map pages.
 * Replaces window.ssAttachSceneMqttClient for ssUseReactMap.
 */

import {
  mqttPayloadToJson,
  mqttPayloadToString,
  setMqttConnected,
  type MqttClientLike,
} from "./client";
import {
  APP_NAME,
  DATA_REGULATED,
  IMAGE_CAMERA,
  SYS_CHILDSCENE_STATUS,
  sceneEventTopic,
  sceneRegulatedTopic,
} from "./topics";
import {
  normalizeChildOverlays,
  setChildOverlaysSnapshot,
  type ChildOverlaysSnapshot,
  type ChildRoiOverlay,
  type ChildSensorOverlay,
  type ChildTripwireOverlay,
} from "../scene/map/childOverlays";
import {
  setRoiOccupancy,
  setSensorAreaColor,
} from "../scene/map/roiOccupancy";

export const CMD_DATABASE = `${APP_NAME}/cmd/database`;

type BoundClient = MqttClientLike & { __ssReactHandlersBound?: boolean };

let childRefreshTimer: number | undefined;
let showTelemetry = false;

function isTelemetryEnabled(): boolean {
  const el = document.getElementById(
    "show-telemetry",
  ) as HTMLInputElement | null;
  return Boolean(el?.checked || showTelemetry);
}

export function setSceneMqttTelemetryEnabled(enabled: boolean): void {
  showTelemetry = enabled;
}

function applyCameraRate(sensorId: string, rateText: string): void {
  const el = document.getElementById(`rate-${sensorId}`);
  if (el) {
    el.textContent = rateText;
    el.classList.remove("telemetry-hide");
  }
  window.ssSceneTelemetry?.setCameraRate?.(sensorId, rateText);
  window.dispatchEvent(
    new CustomEvent("ss-camera-rate", {
      detail: { sensorId, text: rateText },
    }),
  );
}

function schedulePlot(objects: unknown[]): void {
  window.dispatchEvent(
    new CustomEvent("ss-scene-objects", { detail: { objects: objects || [] } }),
  );
}

async function refreshChildOverlays(): Promise<void> {
  const urlEl = document.getElementById(
    "child_metadata_url",
  ) as HTMLInputElement | null;
  const metadataUrl = urlEl?.value;
  if (!metadataUrl) {
    return;
  }
  try {
    const response = await fetch(metadataUrl, {
      cache: "no-store",
      headers: { Accept: "application/json" },
    });
    if (!response.ok) {
      throw new Error(`Child metadata request failed: ${response.status}`);
    }
    const data = (await response.json()) as {
      rois?: unknown;
      tripwires?: unknown;
      sensors?: unknown;
    };
    const next = normalizeChildOverlays(data);
    const roisEl = document.getElementById(
      "id_child_rois",
    ) as HTMLInputElement | null;
    const tripsEl = document.getElementById(
      "child_tripwires",
    ) as HTMLInputElement | null;
    const sensorsEl = document.getElementById(
      "child_sensors",
    ) as HTMLInputElement | null;
    if (roisEl) {
      roisEl.value = JSON.stringify(next.rois);
    }
    if (tripsEl) {
      tripsEl.value = JSON.stringify(next.tripwires);
    }
    if (sensorsEl) {
      sensorsEl.value = JSON.stringify(next.sensors);
    }
    setChildOverlaysSnapshot(next);
    window.dispatchEvent(
      new CustomEvent("ss-child-overlays", { detail: next }),
    );
  } catch (error) {
    console.error("Failed to refresh child-scene overlays", error);
  }
}

function scheduleChildOverlayRefresh(): void {
  if (childRefreshTimer !== undefined) {
    window.clearTimeout(childRefreshTimer);
  }
  childRefreshTimer = window.setTimeout(() => {
    void refreshChildOverlays();
  }, 250);
}

function upsertRoi(
  snap: ChildOverlaysSnapshot,
  meta: ChildRoiOverlay,
): ChildOverlaysSnapshot {
  return {
    ...snap,
    rois: [...snap.rois.filter((r) => r.uuid !== meta.uuid), meta],
  };
}

function upsertTrip(
  snap: ChildOverlaysSnapshot,
  meta: ChildTripwireOverlay,
): ChildOverlaysSnapshot {
  return {
    ...snap,
    tripwires: [...snap.tripwires.filter((t) => t.uuid !== meta.uuid), meta],
  };
}

function upsertSensor(
  snap: ChildOverlaysSnapshot,
  meta: ChildSensorOverlay,
): ChildOverlaysSnapshot {
  return {
    ...snap,
    sensors: [...snap.sensors.filter((s) => s.title !== meta.title), meta],
  };
}

function publishChildSnapshot(next: ChildOverlaysSnapshot): void {
  setChildOverlaysSnapshot(next);
  const roisEl = document.getElementById(
    "id_child_rois",
  ) as HTMLInputElement | null;
  const tripsEl = document.getElementById(
    "child_tripwires",
  ) as HTMLInputElement | null;
  const sensorsEl = document.getElementById(
    "child_sensors",
  ) as HTMLInputElement | null;
  if (roisEl) {
    roisEl.value = JSON.stringify(next.rois);
  }
  if (tripsEl) {
    tripsEl.value = JSON.stringify(next.tripwires);
  }
  if (sensorsEl) {
    sensorsEl.value = JSON.stringify(next.sensors);
  }
  window.dispatchEvent(new CustomEvent("ss-child-overlays", { detail: next }));
}

function currentChildSnapshot(): ChildOverlaysSnapshot {
  const roisEl = document.getElementById(
    "id_child_rois",
  ) as HTMLInputElement | null;
  const tripsEl = document.getElementById(
    "child_tripwires",
  ) as HTMLInputElement | null;
  const sensorsEl = document.getElementById(
    "child_sensors",
  ) as HTMLInputElement | null;
  try {
    return normalizeChildOverlays({
      rois: roisEl?.value ? JSON.parse(roisEl.value) : [],
      tripwires: tripsEl?.value ? JSON.parse(tripsEl.value) : [],
      sensors: sensorsEl?.value ? JSON.parse(sensorsEl.value) : [],
    });
  } catch {
    return { rois: [], tripwires: [], sensors: [] };
  }
}

export function ensureChildMqttSubscriptions(
  client: MqttClientLike | null | undefined,
  force = false,
): boolean {
  if (!client || !client.connected) {
    return false;
  }
  const remote = Array.from(
    document.querySelectorAll("[id^='mqtt_status_remote']"),
  ).map((el) => el.id.split("_").slice(3).join("_"));
  const countEl = document.getElementById(
    "scene_children",
  ) as HTMLInputElement | null;
  const count = countEl ? String(countEl.value || "0") : "0";
  if (!force && count === "0" && remote.length === 0) {
    return false;
  }
  const bound = client as BoundClient & {
    __ssChildTopicsSubscribed?: boolean;
  };
  if (!bound.__ssChildTopicsSubscribed) {
    client.subscribe(`${APP_NAME}${SYS_CHILDSCENE_STATUS}/+`);
    client.subscribe(CMD_DATABASE);
    bound.__ssChildTopicsSubscribed = true;
  }
  remote.forEach((id) => {
    client.publish(`${APP_NAME}${SYS_CHILDSCENE_STATUS}/${id}`, "isConnected");
  });
  return true;
}

function handleMessage(topic: string, data: unknown): void {
  const msg = mqttPayloadToJson(data);

  if (topic === CMD_DATABASE) {
    scheduleChildOverlayRefresh();
    return;
  }

  if (topic.includes(DATA_REGULATED)) {
    const body = (msg && typeof msg === "object" ? msg : {}) as {
      rate?: Record<string, unknown>;
      scene_rate?: unknown;
      objects?: unknown[];
    };
    if (isTelemetryEnabled()) {
      if (body.rate && typeof body.rate === "object") {
        Object.entries(body.rate).forEach(([key, value]) => {
          const fps = Number(value);
          const rateText = `${Number.isFinite(fps) ? fps.toFixed(2) : "--"} FPS`;
          applyCameraRate(key, rateText);
        });
      }
      const sceneRate = Number(body.scene_rate);
      if (Number.isFinite(sceneRate)) {
        const hz = sceneRate.toFixed(1);
        const sceneRateEl = document.getElementById("scene-rate");
        if (sceneRateEl) {
          sceneRateEl.textContent = hz;
        }
        window.ssSceneTelemetry?.setSceneRate?.(hz);
        window.dispatchEvent(
          new CustomEvent("ss-scene-rate", { detail: { hz } }),
        );
      }
    }
    schedulePlot(Array.isArray(body.objects) ? body.objects : []);
    return;
  }

  if (topic.includes("/event/")) {
    const etype = topic.split("/")[2];
    const body = (msg && typeof msg === "object" ? msg : {}) as {
      metadata?: Record<string, unknown>;
      counts?: Record<string, unknown>;
      value?: unknown;
    };
    const meta = body.metadata || {};
    if (etype === "region") {
      if (meta.fromSensor === true) {
        publishChildSnapshot(
          upsertSensor(currentChildSnapshot(), meta as ChildSensorOverlay),
        );
      } else if (meta.uuid) {
        publishChildSnapshot(
          upsertRoi(currentChildSnapshot(), meta as ChildRoiOverlay),
        );
      }
      let occupancy = 0;
      if (body.counts && typeof body.counts === "object") {
        Object.values(body.counts).forEach((count) => {
          if (typeof count === "number") {
            occupancy += count;
          }
        });
        if (meta.uuid) {
          setRoiOccupancy(String(meta.uuid), occupancy);
        }
      }
      if (body.value != null && meta.title) {
        setSensorAreaColor(
          String(meta.title),
          Number(body.value),
          meta.area != null ? String(meta.area) : undefined,
        );
      }
      return;
    }
    if (etype === "tripwire" && meta.uuid) {
      publishChildSnapshot(
        upsertTrip(currentChildSnapshot(), meta as ChildTripwireOverlay),
      );
    }
    return;
  }

  if (topic.includes("singleton")) {
    const body = (msg && typeof msg === "object" ? msg : {}) as {
      id?: string;
      value?: unknown;
      status?: string;
    };
    window.dispatchEvent(
      new CustomEvent("ss-singleton", {
        detail: {
          id: body.id,
          value: body.value,
          status: body.status,
        },
      }),
    );
    return;
  }

  if (topic.includes(IMAGE_CAMERA)) {
    // Camera strip owns JPEG frames when ssReactOwnsCameraStrip.
    return;
  }

  if (topic.includes("/data/camera/")) {
    const camId = topic.slice(topic.lastIndexOf("/") + 1);
    if (isTelemetryEnabled() && msg && typeof msg === "object") {
      const rate = Number((msg as { rate?: unknown }).rate);
      const rateText = `${Number.isFinite(rate) ? rate.toFixed(2) : "--"} FPS`;
      applyCameraRate(camId, rateText);
    }
    return;
  }

  if (topic.includes("/child/status")) {
    const child = topic.slice(topic.lastIndexOf("/") + 1);
    const text = mqttPayloadToString(data);
    const status =
      typeof msg === "string" ? msg : text || String(msg ?? "");
    const el = document.getElementById(`mqtt_status_remote_${child}`);
    if (status === "connected") {
      el?.classList.add("connected");
    } else if (status === "disconnected") {
      el?.classList.remove("connected");
    }
  }
}

/**
 * Bind regulated/event/child handlers. Idempotent per client.
 */
export function attachSceneMqttHandlers(
  client: MqttClientLike,
  sceneId: string,
): void {
  const bound = client as BoundClient;
  if (!client || bound.__ssReactHandlersBound) {
    return;
  }
  bound.__ssReactHandlersBound = true;

  const onConnected = () => {
    const topicInput = document.getElementById(
      "topic",
    ) as HTMLInputElement | null;
    let topicVal = topicInput?.value || "";
    if (!topicVal && sceneId) {
      topicVal = sceneRegulatedTopic(sceneId);
      if (topicInput) {
        topicInput.value = topicVal;
      }
    }
    if (topicVal) {
      client.subscribe(topicVal);
    }
    if (!sceneId) {
      console.warn(
        "MQTT scene handlers: scene_id empty; skipping event subscribe",
      );
      return;
    }
    client.subscribe(sceneEventTopic(sceneId));
    ensureChildMqttSubscriptions(client);
    setMqttConnected(true);
    window.dispatchEvent(new CustomEvent("ss-mqtt-connected"));
    // Camera strip hook owns IMAGE_CAMERA; still subscribe for data rates.
    client.subscribe(`${APP_NAME}/data/camera/+`);
  };

  client.on("connect", onConnected);
  if (client.connected) {
    onConnected();
  }

  client.on("close", () => {
    if (window.ssMqttClient && window.ssMqttClient !== client) {
      return;
    }
    setMqttConnected(false);
    window.ssSceneTelemetry?.clearRates?.();
    window.ssSceneTelemetry?.setSceneRate?.("--");
    window.dispatchEvent(new CustomEvent("ss-telemetry-clear"));
  });

  client.on("message", (topic, data) => {
    handleMessage(String(topic || ""), data);
  });

  client.on("error", (e) => {
    console.log("MQTT error: " + String(e));
  });

  window.ssEnsureChildMqttSubscriptions = (force?: boolean) =>
    ensureChildMqttSubscriptions(window.ssMqttClient, Boolean(force));
}

declare global {
  interface Window {
    ssEnsureChildMqttSubscriptions?: (force?: boolean) => boolean;
    ssSceneTelemetry?: {
      setSceneRate?: (hz: string) => void;
      setCameraRate?: (sensorId: string, text: string) => void;
      clearRates?: () => void;
    };
  }
}
