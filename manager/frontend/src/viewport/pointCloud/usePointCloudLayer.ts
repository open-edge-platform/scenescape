// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useMemo, useRef } from "react";
import { mqttPayloadToJson, type MqttClientLike } from "../../mqtt/client";
import {
  APP_NAME,
  POINTCLOUD_CAMERA,
  cameraCmdTopic,
  pointCloudTopic,
} from "../../mqtt/topics";
import type { SceneCameraBootstrap } from "../../scene/types";
import {
  effectivePointCloudOpacity,
  getViewportState,
  pointCloudSizeOf,
  useViewportStore,
} from "../store";
import type { ViewportWorld } from "../world";
import { decodePointCloudMessage } from "./decode";
import { attachPointCloudLayer } from "./pointCloudLayer";

/** Cap request rate per sensor (~10 fps), same pacing as live JPEG feeds. */
const MIN_REQUEST_INTERVAL_MS = 100;
/** Re-request if a frame is lost so the stream recovers without a remount. */
const RECOVERY_INTERVAL_MS = 2000;

/**
 * Live point clouds for lidar-like cameras in `pointCloudIds` (legacy
 * scenecamera.js "project point cloud"). Request/response pacing: publish
 * `getpointcloud`, draw the reply, request the next frame. Paused or hidden
 * clouds keep their last frame and stop requesting.
 */
export function usePointCloudLayer(
  world: ViewportWorld | null,
  cameras: SceneCameraBootstrap[],
): void {
  const camerasRef = useRef(cameras);
  const resyncRef = useRef<(() => void) | null>(null);
  const camerasKey = useMemo(
    () => cameras.map((c) => `${c.id}:${c.sensorId}`).join("|"),
    [cameras],
  );

  useEffect(() => {
    camerasRef.current = cameras;
    resyncRef.current?.();
    // camerasKey gates resync to membership / sensor-id changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [camerasKey]);

  useEffect(() => {
    if (!world) {
      return;
    }
    const layer = attachPointCloudLayer(world);
    const prefix = `${APP_NAME}${POINTCLOUD_CAMERA}`;
    let client: MqttClientLike | null = null;
    /** sensorId → camera entity id drawing that sensor's cloud. */
    let bySensor = new Map<string, string>();
    /** Sensors that should keep requesting frames (enabled, shown, unpaused). */
    let streaming = new Set<string>();
    const subscribed = new Set<string>();
    const lastRequestAt = new Map<string, number>();
    const lastFrameAt = new Map<string, number>();
    const throttle = new Map<string, number>();

    const request = (sensorId: string) => {
      if (!client) {
        return;
      }
      if (!subscribed.has(sensorId)) {
        try {
          client.subscribe(pointCloudTopic(sensorId));
        } catch {
          /* already subscribed */
        }
        subscribed.add(sensorId);
      }
      client.publish(cameraCmdTopic(sensorId), "getpointcloud");
      lastRequestAt.set(sensorId, performance.now());
    };

    const requestSoon = (sensorId: string) => {
      if (throttle.has(sensorId)) {
        return;
      }
      const wait =
        MIN_REQUEST_INTERVAL_MS -
        (performance.now() - (lastRequestAt.get(sensorId) ?? 0));
      if (wait <= 0) {
        request(sensorId);
        return;
      }
      throttle.set(
        sensorId,
        window.setTimeout(() => {
          throttle.delete(sensorId);
          if (streaming.has(sensorId)) {
            request(sensorId);
          }
        }, wait),
      );
    };

    const sync = () => {
      const s = getViewportState();
      const sensorOf = new Map(
        camerasRef.current.map((c) => [c.id, c.sensorId]),
      );
      const nextBySensor = new Map<string, string>();
      const nextStreaming = new Set<string>();
      const paused = new Set(s.pointCloudPausedIds);
      for (const id of s.pointCloudIds) {
        const e = s.entities[id];
        const sensorId = sensorOf.get(id);
        if (!e || e.type !== "camera" || !e.pointCloud || !sensorId) {
          continue;
        }
        nextBySensor.set(sensorId, id);
        const visible = s.showPointClouds && e.visible;
        layer.setPose(id, e.position, e.rotation);
        layer.setStyle(id, {
          opacity: effectivePointCloudOpacity(s, id),
          size: pointCloudSizeOf(s.pointCloudSizeById, id),
        });
        layer.setVisible(id, visible);
        if (visible && !paused.has(id)) {
          nextStreaming.add(sensorId);
        }
      }
      const keepIds = new Set(nextBySensor.values());
      for (const id of layer.ids()) {
        if (!keepIds.has(id)) {
          layer.remove(id);
        }
      }
      const started = [...nextStreaming].filter((sid) => !streaming.has(sid));
      bySensor = nextBySensor;
      streaming = nextStreaming;
      for (const [sid, timer] of throttle) {
        if (!streaming.has(sid)) {
          window.clearTimeout(timer);
          throttle.delete(sid);
        }
      }
      for (const sid of started) {
        request(sid);
      }
    };

    const onMessage = (topic: unknown, data: unknown) => {
      const t = String(topic || "");
      if (!t.startsWith(prefix)) {
        return;
      }
      const sensorId = t.slice(prefix.length);
      const id = bySensor.get(sensorId);
      // Paused / hidden clouds keep their last frame.
      if (!id || !streaming.has(sensorId)) {
        return;
      }
      lastFrameAt.set(sensorId, performance.now());
      const frame = decodePointCloudMessage(mqttPayloadToJson(data));
      if (frame) {
        layer.update(id, frame);
      }
      requestSoon(sensorId);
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
        subscribed.clear();
        c.on("message", onMessage);
      }
      for (const sid of streaming) {
        request(sid);
      }
    };

    const recovery = window.setInterval(() => {
      const now = performance.now();
      for (const sid of streaming) {
        const last = Math.max(
          lastFrameAt.get(sid) ?? 0,
          lastRequestAt.get(sid) ?? 0,
        );
        if (now - last >= RECOVERY_INTERVAL_MS) {
          request(sid);
        }
      }
    }, RECOVERY_INTERVAL_MS);

    const onConnected = () => bind(window.ssMqttClient);
    window.addEventListener("ss-mqtt-connected", onConnected);
    sync();
    bind(window.ssMqttClient);
    resyncRef.current = sync;

    const unsubStore = useViewportStore.subscribe((s, prev) => {
      if (
        s.structVersion !== prev.structVersion ||
        s.poseVersion !== prev.poseVersion ||
        s.pointCloudIds !== prev.pointCloudIds ||
        s.pointCloudPausedIds !== prev.pointCloudPausedIds ||
        s.pointCloudOpacityById !== prev.pointCloudOpacityById ||
        s.pointCloudSizeById !== prev.pointCloudSizeById ||
        s.showPointClouds !== prev.showPointClouds ||
        s.projectAllActive !== prev.projectAllActive ||
        s.projectAllOpacity !== prev.projectAllOpacity
      ) {
        sync();
      }
    });

    return () => {
      resyncRef.current = null;
      unsubStore();
      window.removeEventListener("ss-mqtt-connected", onConnected);
      window.clearInterval(recovery);
      for (const timer of throttle.values()) {
        window.clearTimeout(timer);
      }
      throttle.clear();
      unbind();
      client = null;
      layer.dispose();
    };
  }, [world]);
}
