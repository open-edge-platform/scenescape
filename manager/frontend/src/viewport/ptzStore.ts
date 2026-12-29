// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect } from "react";
import { create } from "zustand";
import {
  INITIAL_FRAME_GATE,
  PTZ_CLOCK_SKEW_TOLERANCE_MS,
  PTZ_MAX_PAYLOAD_CHARS,
  classifyPTZPose,
  invalidateFrameGate,
  isPTZAway,
  parsePTZMatrixRows,
  parsePTZPose,
  ptzDisplayRows,
  ptzRowsClose,
  updateFrameGate,
  type PTZFrameGate,
  type PTZHome,
  type PTZPoseMsg,
  type PTZPoseScope,
  type PTZPoseState,
} from "../lib/ptzPose";
import { api } from "../lib/rest";
import { mqttPayloadToString, type MqttClientLike } from "../mqtt/client";
import {
  POSITIONING_POSE,
  APP_NAME,
  positioningPoseTopic,
} from "../mqtt/topics";
import type { SceneCameraBootstrap } from "../scene/types";

/**
 * Live PTZ state per camera entity id. Display-only: it never touches
 * `CameraEntity` fields, so a live pose can neither dirty nor be saved.
 */
export interface PTZLiveCamera {
  sensorId: string;
  state: PTZPoseState;
  home: PTZHome;
  gate: PTZFrameGate;
}

interface PTZStore {
  /** Only cameras with a `ptz_calibration` block have an entry. */
  cameras: Record<string, PTZLiveCamera>;
  /** Keep exactly these cameras tracked; new ones start with the home loading. */
  track: (cameras: { id: string; sensorId: string }[]) => void;
  applyPose: (
    cameraId: string,
    msg: PTZPoseMsg,
    scope: PTZPoseScope,
    now?: number,
  ) => void;
  /** The shown live pose passed its `valid_until` without a successor. */
  expire: (cameraId: string) => void;
  setHome: (cameraId: string, home: PTZHome) => void;
}

const MAX_TIMER_MS = 2 ** 31 - 1;

// Timer handles are not reactive state, so they live beside the store.
const expiryTimers = new Map<string, number>();

function clearExpiry(cameraId: string): void {
  window.clearTimeout(expiryTimers.get(cameraId));
  expiryTimers.delete(cameraId);
}

function armExpiry(cameraId: string, state: PTZPoseState): void {
  clearExpiry(cameraId);
  if (state.kind !== "stationary") {
    return;
  }
  const delay =
    Date.parse(state.validUntil) + PTZ_CLOCK_SKEW_TOLERANCE_MS - Date.now();
  expiryTimers.set(
    cameraId,
    window.setTimeout(
      () => usePTZStore.getState().expire(cameraId),
      Number.isFinite(delay) ? Math.min(Math.max(0, delay), MAX_TIMER_MS) : 0,
    ),
  );
}

const gateEqual = (a: PTZFrameGate, b: PTZFrameGate) =>
  a.generation === b.generation &&
  a.notBefore === b.notBefore &&
  a.motionSeen === b.motionSeen &&
  a.stationary === b.stationary;

/** Next entry; bumps the frame-gate generation when the shown pose changes. */
function settle(
  prev: PTZLiveCamera,
  next: { state?: PTZPoseState; home?: PTZHome },
): PTZLiveCamera {
  const state = next.state ?? prev.state;
  const home = next.home ?? prev.home;
  let gate = updateFrameGate(prev.gate, state);
  const before = ptzDisplayRows(prev.state, prev.home);
  const after = ptzDisplayRows(state, home);
  if (before !== after && !ptzRowsClose(before, after)) {
    gate = invalidateFrameGate(gate);
  }
  return { ...prev, state, home, gate };
}

function unchanged(prev: PTZLiveCamera, next: PTZLiveCamera): boolean {
  return (
    prev.state.kind === next.state.kind &&
    prev.home === next.home &&
    gateEqual(prev.gate, next.gate) &&
    // Same pose again: keep the previous object so subscribers stay quiet.
    (prev.state.kind !== "stationary" ||
      ptzRowsClose(
        ptzDisplayRows(prev.state, prev.home),
        ptzDisplayRows(next.state, next.home),
      ))
  );
}

export const usePTZStore = create<PTZStore>()((set, get) => {
  const apply = (cameraId: string, patch: Parameters<typeof settle>[1]) => {
    const prev = get().cameras[cameraId];
    if (!prev) {
      return;
    }
    const next = settle(prev, patch);
    if (!unchanged(prev, next)) {
      set((s) => ({ cameras: { ...s.cameras, [cameraId]: next } }));
    }
  };
  return {
    cameras: {},
    track: (targets) =>
      set((s) => {
        const keep = new Set(targets.map((t) => t.id));
        const cameras: Record<string, PTZLiveCamera> = {};
        for (const { id, sensorId } of targets) {
          cameras[id] = s.cameras[id] ?? {
            sensorId,
            state: { kind: "none" },
            home: { status: "loading" },
            gate: INITIAL_FRAME_GATE,
          };
        }
        for (const id of Object.keys(s.cameras)) {
          if (!keep.has(id)) {
            clearExpiry(id);
          }
        }
        return { cameras };
      }),
    applyPose: (cameraId, msg, scope, now) => {
      const state = classifyPTZPose(msg, scope, now);
      armExpiry(cameraId, state);
      apply(cameraId, { state });
    },
    expire: (cameraId) => {
      if (get().cameras[cameraId]?.state.kind === "stationary") {
        clearExpiry(cameraId);
        apply(cameraId, { state: { kind: "expired" } });
      }
    },
    setHome: (cameraId, home) => apply(cameraId, { home }),
  };
});

export const getPTZState = usePTZStore.getState;

/** True while a PTZ camera is moving, unknown, or rotated away from home. */
export function ptzBlocksSave(cameraId: string): boolean {
  const cam = getPTZState().cameras[cameraId];
  return cam !== undefined && isPTZAway(cam.state, cam.home);
}

/** Gate generation of the PTZ camera with this sensor id, or null if none. */
export function ptzGenerationForSensor(sensorId: string): number | null {
  for (const cam of Object.values(getPTZState().cameras)) {
    if (cam.sensorId === sensorId) {
      return cam.gate.generation;
    }
  }
  return null;
}

/** Load the stored home pose (REST `pose_matrix`) for one PTZ camera. */
export async function loadPTZHome(
  authToken: string,
  cameraId: string,
  sensorId: string,
): Promise<void> {
  let home: PTZHome = { status: "unavailable" };
  try {
    const data = await api.getCamera(authToken, sensorId);
    const rows = parsePTZMatrixRows(data?.pose_matrix);
    if (rows) {
      home = { status: "ready", rows };
    }
  } catch {
    /* unavailable: views behave as for a non-PTZ camera */
  }
  usePTZStore.getState().setHome(cameraId, home);
}

/**
 * Follow `scenescape/positioning/pose/<sensorId>` for every PTZ camera and
 * load each home pose once. Malformed payloads are ignored.
 */
export function usePTZPose(
  sceneId: string,
  authToken: string,
  cameras: SceneCameraBootstrap[],
): void {
  const targetsKey = JSON.stringify(
    cameras
      .filter((c) => c.ptzCalibrationVersion)
      .map((c) => [c.id, c.sensorId, c.ptzCalibrationVersion]),
  );

  useEffect(() => () => usePTZStore.getState().track([]), []);

  useEffect(() => {
    const targets = sceneId
      ? (JSON.parse(targetsKey) as [string, string, string][])
      : [];
    usePTZStore
      .getState()
      .track(targets.map(([id, sensorId]) => ({ id, sensorId })));
    if (targets.length === 0) {
      return;
    }
    for (const [id, sensorId] of targets) {
      if (usePTZStore.getState().cameras[id]?.home.status === "loading") {
        void loadPTZHome(authToken, id, sensorId);
      }
    }

    const prefix = `${APP_NAME}${POSITIONING_POSE}`;
    const bySensor = new Map(
      targets.map(([id, sensorId, version]) => [sensorId, { id, version }]),
    );
    let client: MqttClientLike | null = null;

    const onMessage = (topic: unknown, data: unknown) => {
      const t = String(topic || "");
      const target = t.startsWith(prefix)
        ? bySensor.get(t.slice(prefix.length))
        : undefined;
      if (!target) {
        return;
      }
      const text = mqttPayloadToString(data);
      if (!text || text.length > PTZ_MAX_PAYLOAD_CHARS) {
        return;
      }
      let raw: unknown;
      try {
        raw = JSON.parse(text);
      } catch {
        return;
      }
      const msg = parsePTZPose(raw);
      if (msg) {
        usePTZStore.getState().applyPose(target.id, msg, {
          sceneId,
          calibrationVersion: target.version,
        });
      }
    };

    const unbind = () => {
      client?.removeListener?.("message", onMessage);
      client?.off?.("message", onMessage);
    };

    const bind = (c: MqttClientLike | undefined) => {
      if (!c) {
        return;
      }
      if (c !== client) {
        unbind();
        client = c;
        c.on("message", onMessage);
      }
      // Re-subscribing makes the broker resend the retained pose.
      for (const sensorId of bySensor.keys()) {
        try {
          c.subscribe(positioningPoseTopic(sensorId));
        } catch {
          /* already subscribed */
        }
      }
    };

    const onConnected = () => bind(window.ssMqttClient);
    window.addEventListener("ss-mqtt-connected", onConnected);
    bind(window.ssMqttClient);

    return () => {
      window.removeEventListener("ss-mqtt-connected", onConnected);
      unbind();
      for (const sensorId of bySensor.keys()) {
        try {
          client?.unsubscribe?.(positioningPoseTopic(sensorId));
        } catch {
          /* client already closed */
        }
      }
    };
  }, [sceneId, authToken, targetsKey]);
}
