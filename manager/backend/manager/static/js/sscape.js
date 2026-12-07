// SPDX-FileCopyrightText: (C) 2023 - 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

"use strict";

import {
  APP_NAME,
  CMD_CAMERA,
  CMD_DATABASE,
  DATA_CAMERA,
  DATA_REGULATED,
  IMAGE_CALIBRATE,
  IMAGE_CAMERA,
  POSITIONING_POSE,
  SYS_CHILDSCENE_STATUS,
  REST_URL,
  SUCCESS,
} from "/static/js/constants.js";
import {
  metersToPixels,
  pixelsToMeters,
  setMapOrigin,
  checkMqttConnection,
  readAuthToken,
} from "/static/js/utils.js";
import { plot, clearAllTrails } from "/static/js/marks.js";
import { addSceneMaps } from "/static/js/scene-archive.js";
import {
  initializeCalibration,
  initializeCalibrationSettings,
  startCameraCalibration,
  updateCalibrationView,
  updateCalibrationPTZPose,
  handleAutoCalibrationPose,
  registerAutoCameraCalibration,
} from "/static/js/calibration.js";
import { PTZ_AWAY_MESSAGE } from "/static/js/ptzpose.js";

var svgCanvas = null;
try {
  var _svgBoot = document.getElementById("svgout");
  if (_svgBoot) {
    svgCanvas = Snap(_svgBoot);
  }
} catch (e) {
  svgCanvas = null;
}

/** Bind/rebind Snap to the current legacy map SVG (#svgout or #svgout-snap). */
function ensureSvgCanvas() {
  var el =
    document.getElementById("svgout-snap") ||
    document.querySelector("svg.ss-snap-legacy") ||
    document.getElementById("svgout");
  if (!el) {
    svgCanvas = null;
    return null;
  }
  if (!svgCanvas || svgCanvas.node !== el) {
    svgCanvas = Snap(el);
  }
  return svgCanvas;
}

/** Scene-detail map host is built async after ui-bootstrap; wait for it. */
function sceneMapDomReady() {
  if (
    !document.getElementById("ss-scene-detail-root") &&
    !document.getElementById("ss-legacy-map-parking")
  ) {
    return true;
  }
  return Boolean(
    document.getElementById("ss-map-host") && document.getElementById("map"),
  );
}
import RESTClient from "/static/js/restclient.js";

// Prefer React toast/confirm hosts when present (ViPPET in-page flows).
function ssToastApi() {
  return (
    (window.ssToast && typeof window.ssToast.show === "function"
      ? window.ssToast
      : null) ||
    (window.parent &&
    window.parent !== window &&
    window.parent.ssToast &&
    typeof window.parent.ssToast.show === "function"
      ? window.parent.ssToast
      : null)
  );
}

function ssShowToast(msg, tone) {
  const api = ssToastApi();
  if (api) {
    api.show(String(msg), tone || "info");
    return;
  }
  window.__ssNativeAlert
    ? window.__ssNativeAlert(String(msg))
    : window.alert(String(msg));
}

function ssAskConfirm(message, options) {
  const opts = options || {};
  const req = {
    title: opts.title || "Confirm",
    message: String(message),
    confirmLabel: opts.confirmLabel || "OK",
    cancelLabel: opts.cancelLabel || "Cancel",
    danger: opts.danger !== false,
  };
  const confirmFn =
    (typeof window.ssConfirm === "function" && window.ssConfirm) ||
    (window.parent &&
      window.parent !== window &&
      typeof window.parent.ssConfirm === "function" &&
      window.parent.ssConfirm);
  if (confirmFn) {
    return confirmFn(req);
  }
  return Promise.resolve(
    window.__ssNativeConfirm
      ? window.__ssNativeConfirm(req.message)
      : window.confirm(req.message),
  );
}

(function bridgeAlertToToast() {
  if (!window.__ssNativeAlert) {
    window.__ssNativeAlert = window.alert.bind(window);
  }
  if (!window.__ssNativeConfirm) {
    window.__ssNativeConfirm = window.confirm.bind(window);
  }
  window.alert = function (msg) {
    const text = String(msg);
    const bad =
      /fail|error|invalid|not found|unable|cannot|must/i.test(text) &&
      !/successfully/i.test(text);
    const ok = /success|updated|generated successfully/i.test(text);
    ssShowToast(text, bad ? "bad" : ok ? "ok" : "info");
  };
})();

var points, maps, rois, tripwires, child_rois, child_tripwires, child_sensors;
var childOverlayRefreshTimer;
var childOverlaySnapshot;
var dragging, drawing, adding, editing, fullscreen;

function isReactMap() {
  return (
    Boolean(window.ssUseReactMap) ||
    document.body.classList.contains("ss-use-react-map")
  );
}

/** Publish child overlays to React ChildOverlaysLayer (meters, not pixels). */
function dispatchChildOverlays(rois, tripwires, sensors) {
  child_rois = Array.isArray(rois) ? rois : [];
  child_tripwires = Array.isArray(tripwires) ? tripwires : [];
  child_sensors = Array.isArray(sensors) ? sensors : [];
  childOverlaySnapshot = JSON.stringify({
    rois: child_rois,
    tripwires: child_tripwires,
    sensors: child_sensors,
  });
  $("#id_child_rois").val(JSON.stringify(child_rois));
  $("#child_tripwires").val(JSON.stringify(child_tripwires));
  $("#child_sensors").val(JSON.stringify(child_sensors));
  window.dispatchEvent(
    new CustomEvent("ss-child-overlays", {
      detail: {
        rois: child_rois,
        tripwires: child_tripwires,
        sensors: child_sensors,
      },
    }),
  );
}

function upsertChildRoi(meta) {
  if (!meta || !meta.uuid) {
    return;
  }
  const next = (child_rois || []).filter((r) => r.uuid !== meta.uuid);
  next.push(meta);
  dispatchChildOverlays(next, child_tripwires || [], child_sensors || []);
}

function upsertChildTripwire(meta) {
  if (!meta || !meta.uuid) {
    return;
  }
  const next = (child_tripwires || []).filter((t) => t.uuid !== meta.uuid);
  next.push(meta);
  dispatchChildOverlays(child_rois || [], next, child_sensors || []);
}

function upsertChildSensor(meta) {
  if (!meta || !meta.title) {
    return;
  }
  const next = (child_sensors || []).filter((s) => s.title !== meta.title);
  next.push(meta);
  dispatchChildOverlays(child_rois || [], child_tripwires || [], next);
}
var g;
var radius = 5;
var scale = 30.0; // Default map scale in pixels/meter
function sceneIdFromBootstrap() {
  var boot = document.getElementById("ss-scene-detail-bootstrap");
  if (!boot || !boot.textContent) {
    return "";
  }
  try {
    var data = JSON.parse(boot.textContent);
    return data.scene && data.scene.id ? String(data.scene.id) : "";
  } catch (err) {
    return "";
  }
}

// Prefer #scene when present (ensureSceneDetailDom / calibrate pages); else bootstrap.
function resolveSceneId() {
  return $("#scene").val() || sceneIdFromBootstrap() || "";
}

var scene_id = resolveSceneId();

/** Re-read scene id after static-shell bootstrap creates #scene. */
function refreshSceneId() {
  var next = resolveSceneId();
  if (next) {
    var changed = next !== scene_id;
    scene_id = next;
    if (changed && typeof socket !== "undefined" && socket.connected) {
      socket.emit("register_scene", { scene_id });
    }
  }
  return scene_id;
}
window.ssRefreshSceneId = refreshSceneId;
var icon_size = 24;
var show_telemetry = false;
var show_trails = false;
var pendingPlotObjects = null;
var plotRafId = null;
var pendingCalibrateMsg = null;

function schedulePlot(objects) {
  pendingPlotObjects = objects;
  if (plotRafId != null) return;
  plotRafId = requestAnimationFrame(function () {
    plotRafId = null;
    var objs = pendingPlotObjects;
    pendingPlotObjects = null;
    // Always notify React (2D map / 3D viewport / Telemetry). Snap plots only
    // when the legacy map still owns the canvas.
    window.dispatchEvent(
      new CustomEvent("ss-scene-objects", {
        detail: { objects: objs || [] },
      }),
    );
    if (window.ssUseReactMap) {
      return;
    }
    plot(
      objs,
      scale,
      scene_y_max,
      svgCanvas,
      show_telemetry,
      show_trails,
      assetMarkColors,
    );
  });
}

function isCalibratePage() {
  return window.location.href.includes("/cam/calibrate/");
}

function calibrateSensorId() {
  return $("#sensor_id").val() || "";
}

function requestCalibrateFrames(client) {
  var sensorId = calibrateSensorId();
  var mqttClient = client || window.ssMqttClient;
  if (!mqttClient || !sensorId) {
    return;
  }
  mqttClient.publish(APP_NAME + CMD_CAMERA + sensorId, "getcalibrationimage");
}

function applyCalibrationImage(msg) {
  if (!msg || !msg.image) {
    return false;
  }
  if (!window.camera_calibration || !window.camera_calibration.camCanvas) {
    pendingCalibrateMsg = msg;
    return false;
  }
  pendingCalibrateMsg = null;
  updateCalibrationView(msg);
  return true;
}

function flushPendingCalibrationImage(client) {
  if (pendingCalibrateMsg) {
    applyCalibrationImage(pendingCalibrateMsg);
  }
  requestCalibrateFrames(client);
}

function cameraPreviewIsLive(sensorId) {
  if (!sensorId) {
    return false;
  }
  var escaped =
    typeof CSS !== "undefined" && CSS.escape
      ? CSS.escape(String(sensorId))
      : String(sensorId);
  var img =
    document.querySelector('[data-ss-card-sensor="' + escaped + '"]') ||
    document.getElementById("card-preview-" + sensorId);
  if (!img || img.classList.contains("display-none")) {
    return false;
  }
  var src = img.currentSrc || img.getAttribute("src") || "";
  if (!src || src.indexOf("offline.png") !== -1) {
    return false;
  }
  return img.naturalWidth > 0 || src.indexOf("data:image") === 0;
}

function applyCameraRate(sensorId, rateText) {
  if (!cameraPreviewIsLive(sensorId)) {
    return false;
  }
  var rateEl = document.getElementById("rate-" + sensorId);
  var rateFilmEl = document.getElementById("rate-film-" + sensorId);
  if (rateEl) {
    rateEl.innerText = rateText;
    rateEl.classList.remove("telemetry-hide");
  }
  if (rateFilmEl) {
    rateFilmEl.innerText = rateText;
    rateFilmEl.classList.remove("telemetry-hide");
  }
  if (
    window.ssSceneTelemetry &&
    typeof window.ssSceneTelemetry.setCameraRate === "function"
  ) {
    window.ssSceneTelemetry.setCameraRate(sensorId, rateText);
  }
  window.dispatchEvent(
    new CustomEvent("ss-camera-rate", {
      detail: { sensorId: sensorId, text: rateText },
    }),
  );
  return true;
}
var scene_y_max = 480; // Scene image height in SVG user units
var scene_map_width = 0; // Scene image width in SVG user units
// Extra viewBox room so labels above/beside edge markers are not clipped.
var MAP_LABEL_PAD_TOP = 32;
var MAP_LABEL_PAD_SIDE = 72;
var MAP_LABEL_PAD_BOTTOM = 12;

function sceneMapViewBox(width, height) {
  var w = Number(width) || 0;
  var h = Number(height) || 0;
  return (
    -MAP_LABEL_PAD_SIDE +
    " " +
    -MAP_LABEL_PAD_TOP +
    " " +
    (w + MAP_LABEL_PAD_SIDE * 2) +
    " " +
    (h + MAP_LABEL_PAD_TOP + MAP_LABEL_PAD_BOTTOM)
  );
}

var is_coloring_enabled = false; // Default state of the coloring feature
var sceneBootstrap = document.getElementById("ss-scene-detail-bootstrap");
var assetMarkColors = sceneBootstrap
  ? JSON.parse(sceneBootstrap.textContent).assetMarkColors || {}
  : {};
var roi_color_sectors = {};
var singleton_color_sectors = {};

points = maps = rois = tripwires = [];
dragging = drawing = adding = editing = fullscreen = false;

const socket = io({
  path: "/api/v1/autocalibration/socket.io",
  transports: ["websocket"],
});

socket.on("connect", async () => {
  console.log("Connected to WebSocket:", socket.id);
  refreshSceneId();
  if (scene_id) {
    socket.emit("register_scene", { scene_id });
  }
});

socket.on("calibration_result", async (notification) => {
  console.log("Calibration result received:", notification);
  if (notification.result && notification.result.status === "success") {
    handleAutoCalibrationPose(notification.result);
  } else if (notification.result) {
    alert("Calibration failed: " + notification.result.message);
  }
});

// Force page reload on back button press
if (window.performance && window.performance.navigation.type == 2) {
  location.reload();
}

function isSceneDetailMap() {
  return (
    !!document.querySelector(".scene-map-stage") &&
    !$("#map").hasClass("singletonCal")
  );
}

function svgPointerToScene(e) {
  var svg = document.getElementById("svgout");
  if (!svg) {
    return [0, 0];
  }
  var ctm = svg.getScreenCTM();
  if (ctm) {
    var pt = svg.createSVGPoint();
    pt.x = e.clientX;
    pt.y = e.clientY;
    pt = pt.matrixTransform(ctm.inverse());
    return [Math.round(pt.x), Math.round(pt.y)];
  }
  var offset = $("#svgout").offset();
  return [parseInt(e.pageX - offset.left), parseInt(e.pageY - offset.top)];
}

function syncReactMapOverlay() {
  var reactSvg = document.querySelector("svg.ss-react-scene-map");
  var snap = document.querySelector("svg.ss-snap-legacy, svg#svgout-snap");
  if (!reactSvg || !snap) {
    return;
  }
  var vb =
    reactSvg.getAttribute("viewBox") ||
    (scene_map_width && scene_y_max
      ? "0 0 " + scene_map_width + " " + scene_y_max
      : "");
  var par = reactSvg.getAttribute("preserveAspectRatio") || "xMidYMid meet";
  if (vb) {
    snap.setAttribute("viewBox", vb);
  }
  snap.setAttribute("preserveAspectRatio", par);
  snap.removeAttribute("width");
  snap.removeAttribute("height");
  snap.style.width = "100%";
  snap.style.height = "100%";
}

function fitSceneMapDisplay() {
  var stage = document.querySelector(".scene-map-stage");
  if (!stage || !isSceneDetailMap()) {
    return;
  }

  // React map fills the stage; marks live on the Snap overlay. Both must
  // share the same viewBox so resize only changes display scale.
  if (document.body.classList.contains("ss-use-react-map")) {
    syncReactMapOverlay();
    return;
  }

  var svg = document.getElementById("svgout");
  if (!svg || !scene_map_width || !scene_y_max) {
    return;
  }

  svg.setAttribute("viewBox", sceneMapViewBox(scene_map_width, scene_y_max));
  svg.setAttribute("preserveAspectRatio", "xMidYMid meet");

  var maxW;
  var maxH;
  if (document.body.classList.contains("is-map-fullscreen")) {
    maxW = Math.max(stage.clientWidth || window.innerWidth - 24, 100);
    maxH = Math.max(window.innerHeight - 96, 200);
  } else {
    // Prefer the laid-out stage box so the map never overflows into tabs/controls.
    maxW = Math.max(stage.clientWidth || window.innerWidth - 48, 100);
    var stageH = stage.clientHeight;
    if (stageH >= 80) {
      maxH = stageH;
    } else {
      maxH = Math.round(window.innerHeight * 0.55);
    }
  }

  var scaleFit = Math.min(maxW / scene_map_width, maxH / scene_y_max);
  if (!Number.isFinite(scaleFit) || scaleFit <= 0) {
    return;
  }

  var displayW = Math.round(scene_map_width * scaleFit);
  var displayH = Math.round(scene_y_max * scaleFit);
  svg.setAttribute("width", displayW);
  svg.setAttribute("height", displayH);
  $(svg).width(displayW).height(displayH);
}

window.fitSceneMapDisplay = fitSceneMapDisplay;

/** True when scene-detail Live View toggle is checked (missing → off). */
function isLiveViewEnabled() {
  return $("input#live-view").is(":checked");
}

/** True when a strip card already shows a snapshot frame. */
function cameraStripHasPreview(anchor) {
  var img =
    anchor && anchor.tagName === "IMG"
      ? anchor
      : anchor && anchor.querySelector
        ? anchor.querySelector(
            "img[data-ss-card-sensor], img[id^='card-preview-']",
          )
        : null;
  if (!img || img.classList.contains("display-none")) {
    return false;
  }
  var src = img.currentSrc || img.getAttribute("src") || "";
  if (!src || src.indexOf("offline.png") !== -1) {
    return false;
  }
  return img.naturalWidth > 0 || src.indexOf("data:image") === 0;
}

/** Re-request camera strip snapshots (React cards may mount after MQTT connect). */
window.ssRefreshCameraSnapshots = function () {
  var client = window.ssMqttClient;
  if (!client) {
    return;
  }
  if (!$(".snapshot-image").length) {
    return;
  }
  if (!isCalibratePage()) {
    try {
      client.subscribe(APP_NAME + IMAGE_CAMERA + "+");
    } catch (e) {
      /* already subscribed */
    }
  }
  $(".snapshot-image").each(function () {
    var topics = {};
    var primary =
      this.getAttribute("data-topic") ||
      this.getAttribute("topic") ||
      $(this).attr("topic");
    var byName = this.getAttribute("data-topic-name");
    if (primary) {
      topics[primary] = true;
    }
    if (byName) {
      topics[byName] = true;
    }
    Object.keys(topics).forEach(function (topic) {
      client.publish(topic, "getimage");
    });
  });
};

function sensorHasMapGeometry(sensor) {
  if (!sensor || !sensor.area || sensor.area === "scene") {
    return false;
  }
  if (sensor.area === "circle") {
    return (
      Number.isFinite(Number(sensor.x)) &&
      Number.isFinite(Number(sensor.y)) &&
      Number.isFinite(Number(sensor.radius))
    );
  }
  if (sensor.area === "poly") {
    return Array.isArray(sensor.points) && sensor.points.length >= 3;
  }
  return false;
}

/** Draw / refresh singleton sensors from React-rendered .singleton cards. */
window.ssDrawSingletonSensors = function () {
  // React SensorLayer owns local sensors when the React map is active.
  if (window.ssUseReactMap) {
    return;
  }
  if (typeof svgCanvas === "undefined" || !svgCanvas) {
    return;
  }
  $(".singleton").each(function () {
    var raw = $(".area-json", this).val();
    if (!raw) {
      return;
    }
    var sensor;
    try {
      sensor = $.parseJSON(raw);
    } catch (e) {
      return;
    }
    if (!sensorHasMapGeometry(sensor)) {
      return;
    }
    var i = $(".sensor-id", this).text();
    if (!i) {
      return;
    }
    var title =
      ($(this).attr("data-sensor-name") || "").trim() ||
      $(".card-header", this).clone().children().remove().end().text().trim();
    if (title) {
      sensor.title = title;
    }
    drawSensor(sensor, i, "sensor");
    if (sensor.sectors && sensor.sectors.thresholds.length > 0) {
      singleton_color_sectors[i] = sensor.sectors;
    }
  });
};

window.ssRemoveSingletonSensor = function (sensorId) {
  if (!sensorId) {
    return;
  }
  var sel = "#sensor_" + sensorId;
  if (svgCanvas && typeof svgCanvas.select === "function") {
    var snapEl = svgCanvas.select(sel);
    if (snapEl) {
      snapEl.remove();
      return;
    }
  }
  var el = document.getElementById("sensor_" + sensorId);
  if (el) {
    el.remove();
  }
};

if (isCalibratePage()) {
  // distortion available only for supporting video analytics microservice
  initializeCalibration(scene_id, socket);
}

function getColorForValue(roi_id, value, sectors) {
  let color_for_occupancy = "white";
  if (sectors[roi_id]) {
    const { thresholds, range_max } = sectors[roi_id];
    if (value <= range_max) {
      for (const sector of thresholds) {
        if (value >= sector.color_min) {
          color_for_occupancy = sector.color;
        }
      }
    }
  }
  return color_for_occupancy;
}

/** Accept nested Scene.roiJSON shape or flat model flush shape. */
function normalizeOccupancySectors(entry) {
  if (!entry) {
    return null;
  }
  var raw = entry.sectors;
  if (!raw) {
    return null;
  }
  if (Array.isArray(raw.thresholds)) {
    return {
      thresholds: raw.thresholds,
      range_max:
        raw.range_max != null
          ? Number(raw.range_max)
          : entry.range_max != null
            ? Number(entry.range_max)
            : 10,
    };
  }
  if (Array.isArray(raw)) {
    return {
      thresholds: raw,
      range_max: entry.range_max != null ? Number(entry.range_max) : 10,
    };
  }
  return null;
}

window.ssSyncRoiColorSectors = function (uuid, sectorsPayload) {
  if (!uuid || !sectorsPayload) {
    return;
  }
  var normalized = normalizeOccupancySectors({
    sectors: sectorsPayload,
    range_max: sectorsPayload.range_max,
  });
  if (normalized && normalized.thresholds.length > 0) {
    roi_color_sectors[uuid] = normalized;
  }
};

/** Decode mqtt.js Buffer / Uint8Array / string payloads to text. */
function mqttPayloadToString(data) {
  if (data == null) {
    return "";
  }
  if (typeof data === "string") {
    return data;
  }
  if (typeof data.toString === "function") {
    // Prefer Buffer/Uint8Array utf8; avoid Array.toString comma-join.
    if (
      typeof TextDecoder !== "undefined" &&
      (data instanceof Uint8Array ||
        (typeof ArrayBuffer !== "undefined" &&
          ArrayBuffer.isView &&
          ArrayBuffer.isView(data)))
    ) {
      try {
        return new TextDecoder().decode(data);
      } catch (e) {
        /* fall through */
      }
    }
    try {
      return data.toString("utf8");
    } catch (e) {
      return data.toString();
    }
  }
  return String(data);
}

function mqttPayloadToJson(data) {
  var text = mqttPayloadToString(data);
  try {
    return JSON.parse(text);
  } catch (error) {
    return text;
  }
}

/**
 * Bind regulated/event/mark/image handlers on an MQTT client.
 * React scene-detail owns connect and calls this so Snap marks stay live.
 */
window.ssAttachSceneMqttClient = function (client) {
  if (!client || client.__ssSceneHandlersBound) {
    return;
  }
  client.__ssSceneHandlersBound = true;
  refreshSceneId();

  function onSceneMqttConnected() {
    console.log("MQTT scene handlers connected");
    refreshSceneId();
    var topicVal = $("#topic").val();
    if (
      (topicVal === undefined || topicVal === null || topicVal === "") &&
      scene_id
    ) {
      topicVal = APP_NAME + DATA_REGULATED + scene_id;
    }
    if (topicVal) {
      client.subscribe(topicVal);
      console.log("Subscribed to " + topicVal);
    }

    if (!scene_id) {
      console.warn(
        "MQTT scene handlers: scene_id empty; skipping event subscribe",
      );
      return;
    }
    client.subscribe(APP_NAME + "/event/" + "+/" + scene_id + "/+/+");
    console.log(
      "Subscribed to " + APP_NAME + "/event/" + "+/" + scene_id + "/+/+",
    );

    window.ssEnsureChildMqttSubscriptions?.();

    $("#mqtt_status").addClass("connected");
    window.dispatchEvent(
      new CustomEvent("ss-mqtt-status", { detail: { connected: true } }),
    );
    window.dispatchEvent(new CustomEvent("ss-mqtt-connected"));

    if (isCalibratePage()) {
      var calSensor = calibrateSensorId();
      if (calSensor) {
        client.subscribe(APP_NAME + IMAGE_CALIBRATE + calSensor);
        // PTZ cameras: follow the live pose on the calibration page.
        if ($("#ptz_calibration_version").val()) {
          client.subscribe(APP_NAME + POSITIONING_POSE + calSensor);
        }
      }
      requestCalibrateFrames(client);
    } else {
      client.subscribe(APP_NAME + IMAGE_CAMERA + "+");
    }

    if (!window.ssReactOwnsCameraStrip) {
      window.ssRefreshCameraSnapshots();
      window.setTimeout(function () {
        window.ssRefreshCameraSnapshots();
      }, 500);
      window.setTimeout(function () {
        window.ssRefreshCameraSnapshots();
      }, 1500);
      $(document)
        .off("change.ssLiveView", "input#live-view")
        .on("change.ssLiveView", "input#live-view", function () {
          if ($(this).is(":checked")) {
            window.ssRefreshCameraSnapshots();
            $("#ss-tab-cameras").click();
            $(".camera-card").addClass("live-view");
          } else {
            $(".camera-card").removeClass("live-view");
          }
        });
    }
  }

  client.on("connect", onSceneMqttConnected);
  // mqtt.js does not re-emit "connect" if the socket is already up when we attach.
  if (client.connected) {
    onSceneMqttConnected();
  }

  client.on("close", function () {
    // Reconnect replaces the client; ignore close from the superseded socket.
    if (window.ssMqttClient && window.ssMqttClient !== client) {
      return;
    }
    $("[id^='mqtt_status']").removeClass("connected");
    $(".rate").text("--");
    $("#scene-rate").text("--");
    if (
      window.ssSceneTelemetry &&
      typeof window.ssSceneTelemetry.clearRates === "function"
    ) {
      window.ssSceneTelemetry.clearRates();
    }
    if (
      window.ssSceneTelemetry &&
      typeof window.ssSceneTelemetry.setSceneRate === "function"
    ) {
      window.ssSceneTelemetry.setSceneRate("--");
    }
    window.dispatchEvent(new CustomEvent("ss-telemetry-clear"));
    window.dispatchEvent(
      new CustomEvent("ss-mqtt-status", { detail: { connected: false } }),
    );
  });

  client.on("message", function (topic, data) {
    var msg = mqttPayloadToJson(data);

    if (topic === APP_NAME + CMD_DATABASE) {
      scheduleChildOverlayRefresh();
    } else if (topic.includes(DATA_REGULATED)) {
      if (show_telemetry) {
        if (msg.rate && typeof msg.rate === "object") {
          for (const [key, value] of Object.entries(msg.rate)) {
            var fps = Number(value);
            var rateText =
              (Number.isFinite(fps) ? fps.toFixed(2) : "--") + " FPS";
            applyCameraRate(key, rateText);
          }
        }

        var sceneRateEl = document.getElementById("scene-rate");
        var sceneRate = Number(msg.scene_rate);
        if (Number.isFinite(sceneRate)) {
          var sceneRateText = sceneRate.toFixed(1);
          if (sceneRateEl) {
            sceneRateEl.innerText = sceneRateText;
          }
          if (
            window.ssSceneTelemetry &&
            typeof window.ssSceneTelemetry.setSceneRate === "function"
          ) {
            window.ssSceneTelemetry.setSceneRate(sceneRateText);
          }
          window.dispatchEvent(
            new CustomEvent("ss-scene-rate", {
              detail: { hz: sceneRateText },
            }),
          );
        }
      }

      schedulePlot(msg.objects || []);
    } else if (topic.includes("event")) {
      var etype = topic.split("/")[2];
      if (etype == "region") {
        if (isReactMap()) {
          if (msg["metadata"]?.fromSensor == true) {
            upsertChildSensor(msg["metadata"]);
          } else {
            upsertChildRoi(msg["metadata"]);
          }
        } else if (msg["metadata"]?.fromSensor == true) {
          drawSensor(msg["metadata"], msg["metadata"]["title"], "child_sensor");
        } else {
          drawRoi(msg["metadata"], msg["metadata"]["uuid"], "child_roi");
        }
        var counts = msg["counts"];
        var occupancy = 0;
        if (counts && typeof counts === "object") {
          Object.keys(counts).forEach(function (category) {
            var count = counts[category];
            if (typeof count === "number") {
              occupancy += count;
            }
          });
          setROIColor(msg["metadata"]["uuid"], occupancy);
        }

        var value = msg["value"];
        if (value) {
          setSensorColor(
            msg["metadata"]["title"],
            value,
            msg["metadata"]["area"],
          );
        }
      } else if (etype == "tripwire") {
        var trip = msg["metadata"];
        if (isReactMap()) {
          upsertChildTripwire(trip);
        } else {
          trip.points[0] = metersToPixels(trip.points[0], scale, scene_y_max);
          trip.points[1] = metersToPixels(trip.points[1], scale, scene_y_max);
          newTripwire(trip, msg["metadata"]["uuid"], "child_tripwire");
        }
      }
    } else if (topic.includes("singleton")) {
      plotSingleton(msg);
    } else if (topic.includes(IMAGE_CALIBRATE)) {
      applyCalibrationImage(msg);
    } else if (topic.includes(POSITIONING_POSE)) {
      updateCalibrationPTZPose(msg);
    } else if (topic.includes(IMAGE_CAMERA)) {
      if (isCalibratePage() || window.ssReactOwnsCameraStrip) {
        return;
      }
      if ($(".snapshot-image").length) {
        var id = topic.split("camera/")[1];
        var live = isLiveViewEnabled();
        var previewImgs = document.querySelectorAll(
          "[id='" +
            id +
            "'], [id='card-preview-" +
            id +
            "'], [data-ss-card-sensor='" +
            id +
            "'], [data-ss-card-name='" +
            id +
            "']",
        );
        previewImgs.forEach(function (img) {
          if (!live && cameraStripHasPreview(img)) {
            return;
          }
          if (!msg || !msg.image) {
            return;
          }
          img.setAttribute("src", "data:image/jpeg;base64," + msg.image);
          img.classList.remove("display-none");
          var offline = img.parentElement
            ? img.parentElement.querySelectorAll(".cam-offline")
            : [];
          offline.forEach(function (el) {
            el.style.display = "none";
            el.hidden = true;
          });
        });

        if (live) {
          client.publish(APP_NAME + CMD_CAMERA + id, "getimage");
        }
      }
    } else if (topic.includes(DATA_CAMERA)) {
      var camId = topic.slice(topic.lastIndexOf("/") + 1);
      if (show_telemetry) {
        var camFps = Number(msg.rate);
        var camRateText =
          (Number.isFinite(camFps) ? camFps.toFixed(2) : "--") + " FPS";
        applyCameraRate(camId, camRateText);
      }
      $("#updated-" + camId).text(msg.timestamp);
    } else if (topic.includes("/child/status")) {
      var child = topic.slice(topic.lastIndexOf("/") + 1);
      if (msg === "connected") {
        console.log(child + msg);
        $("#mqtt_status_remote_" + child).addClass("connected");
      } else if (msg === "disconnected") {
        $("#mqtt_status_remote_" + child).removeClass("connected");
      }
    }
  });

  client.on("error", function (e) {
    console.log("MQTT error: " + e);
  });

  if (!window.ssReactOwnsMqtt) {
    $("#disconnect")
      .off("click.ssMqttDisconnect")
      .on("click.ssMqttDisconnect", function () {
        sessionStorage.setItem("connectToMqtt", false);
        client.end();
      });
  }

  var snapshotTopic = APP_NAME + CMD_CAMERA + $("#sensor_id").val();
  $("#snapshot").on("click", function () {
    client.publish(snapshotTopic, "getcalibrationimage");
  });
};

// React may create the MQTT client before this module loads; bind it now.
if (window.ssMqttClient) {
  window.ssAttachSceneMqttClient(window.ssMqttClient);
}

async function checkBrokerConnections() {
  // React scene-detail owns connect when ssReactOwnsMqtt / ssUseReactMap is set.
  if (window.ssReactOwnsMqtt || window.ssUseReactMap) {
    return;
  }

  const urlSecure = "wss://" + window.location.host + "/mqtt";

  try {
    await checkMqttConnection(urlSecure);
  } catch (error) {
    console.error("MQTT port not available:", error);
    return;
  }

  const currentBroker = $("#broker").val();
  const updatedBroker = currentBroker.replace(
    "localhost",
    window.location.host,
  );
  $("#broker").val(updatedBroker);
  console.log(`Url ${urlSecure} is open`);

  $("#connect")
    .off("click.ssMqttConnect")
    .on("click.ssMqttConnect", function () {
      var brokerInput = document.getElementById("broker");
      var brokerUrl =
        brokerInput && "value" in brokerInput
          ? brokerInput.value
          : $("#broker").val();
      console.log("Attempting to connect to " + brokerUrl);
      if (
        window.ssMqttClient &&
        typeof window.ssMqttClient.end === "function"
      ) {
        try {
          window.ssMqttClient.end(true);
        } catch (e) {
          /* ignore */
        }
      }
      var client = mqtt.connect(brokerUrl);
      window.ssMqttClient = client;
      sessionStorage.setItem("connectToMqtt", true);
      window.ssAttachSceneMqttClient(client);
    });

  // Connect by default
  var connectToMqtt = sessionStorage.getItem("connectToMqtt");
  if (connectToMqtt === null || connectToMqtt) {
    $("#connect").trigger("click");
    if ($("#snapshot").length != 0) {
      $("#snapshot").trigger("click");
    }
  }
}

$("#auto-autocalibration").on("click", async function () {
  const btn = document.getElementById("auto-autocalibration");
  if (btn?.dataset.registrationRetry === "1") {
    await registerAutoCameraCalibration(scene_id, socket);
    return;
  }

  const camera_id = $("#sensor_id").val();
  if (window.camera_calibration?.isPTZAwayFromHome()) {
    alert(PTZ_AWAY_MESSAGE);
    return;
  }
  btn.disabled = true;

  if (socket.connected) {
    socket.emit("register_camera", { camera_id: camera_id });
    console.log("Registered camera with WebSocket:", camera_id);
  } else {
    console.warn(
      "WebSocket not connected, calibration results will not be received via WebSocket",
    );
  }
  var camera_intrinsics = [
    [
      parseFloat($("#id_intrinsics_fx").val()),
      0,
      parseFloat($("#id_intrinsics_cx").val()),
    ],
    [
      0,
      parseFloat($("#id_intrinsics_fy").val()),
      parseFloat($("#id_intrinsics_cy").val()),
    ],
    [0, 0, 1],
  ];

  let image = camera_calibration.camCanvas.image.src;
  if (image.startsWith("data:image/")) {
    image = image.split(",")[1];
  }

  const data = await startCameraCalibration(
    camera_id,
    image,
    camera_intrinsics,
  );
  if (data.status === "error") {
    console.log("Calibration failed");
  } else {
    console.log("Calibration started:", data);
  }
});

// The React shell builds #scale and #map-origin-* after this module may have
// loaded, so read them again whenever geometry is about to be used.
function readMapGeometryFromDom() {
  var nextScale = parseFloat($("#scale").val());
  if (Number.isFinite(nextScale) && nextScale > 0) {
    scale = nextScale;
  }
  if ($("#map-origin-x").length) {
    setMapOrigin([
      parseFloat($("#map-origin-x").val()),
      parseFloat($("#map-origin-y").val()),
    ]);
  }
}

async function refreshChildSceneOverlays() {
  const metadataUrl = document.getElementById("child_metadata_url")?.value;
  if (!metadataUrl) return;
  // Snap canvas only required when React does not own the map overlays.
  if (!isReactMap() && !ensureSvgCanvas()) return;
  readMapGeometryFromDom();

  try {
    const response = await fetch(metadataUrl, {
      cache: "no-store",
      headers: { Accept: "application/json" },
    });
    if (!response.ok) {
      throw new Error(`Child metadata request failed: ${response.status}`);
    }

    const data = await response.json();
    const nextRois = Array.isArray(data.rois) ? data.rois : [];
    const nextTripwires = Array.isArray(data.tripwires) ? data.tripwires : [];
    const nextSensors = Array.isArray(data.sensors) ? data.sensors : [];
    const snapshot = JSON.stringify({
      rois: nextRois,
      tripwires: nextTripwires,
      sensors: nextSensors,
    });
    if (snapshot === childOverlaySnapshot) return;

    if (isReactMap()) {
      dispatchChildOverlays(nextRois, nextTripwires, nextSensors);
      return;
    }

    // A later map re-init redraws from these inputs, so keep them current.
    $("#id_child_rois").val(JSON.stringify(nextRois));
    $("#child_tripwires").val(JSON.stringify(nextTripwires));
    $("#child_sensors").val(JSON.stringify(nextSensors));

    removeMissingChildOverlays("child_roi", nextRois, "uuid");
    removeMissingChildOverlays("child_tripwire", nextTripwires, "uuid");
    removeMissingChildOverlays("child_sensor", nextSensors, "title");

    nextRois.forEach((region) => drawRoi(region, region.uuid, "child_roi"));
    nextTripwires.forEach((tripwire) => {
      const points = tripwire.points.map((point) =>
        metersToPixels(point, scale, scene_y_max),
      );
      newTripwire({ ...tripwire, points }, tripwire.uuid, "child_tripwire");
    });
    nextSensors.forEach((sensor) =>
      drawSensor(
        { ...sensor, points: sensor.points?.map((point) => [...point]) },
        sensor.title,
        "child_sensor",
      ),
    );

    child_rois = nextRois;
    child_tripwires = nextTripwires;
    child_sensors = nextSensors;
    childOverlaySnapshot = snapshot;
  } catch (error) {
    console.error("Failed to refresh child-scene overlays", error);
  }
}

function removeMissingChildOverlays(prefix, items, key) {
  const currentIds = new Set(items.map((item) => `${prefix}_${item[key]}`));
  ensureSvgCanvas()
    .node.querySelectorAll(`g[id^="${prefix}_"]`)
    .forEach((group) => {
      if (!currentIds.has(group.id)) group.remove();
    });
  if (!window.ssUseReactMap) {
    numberRois();
    numberTripwires();
  }
}

/**
 * Subscribe to child status / database topics when the scene has children.
 * Safe to call after the first in-place child add (initial connect skipped
 * these when #scene_children was still 0). Also accepts live MQTT status
 * nodes so a React state update that has not yet flushed #scene_children
 * still arms subscriptions.
 */
window.ssEnsureChildMqttSubscriptions = function (force) {
  var client = window.ssMqttClient;
  if (!client || !client.connected) {
    return false;
  }
  var remote_childs = $("[id^='mqtt_status_remote']")
    .map((_, el) => el.id.split("_").slice(3).join("_"))
    .get();
  var countEl = document.getElementById("scene_children");
  var count = countEl ? String(countEl.value || "0") : "0";
  // `force` covers the first in-place child add before React flushes the count.
  if (!force && count === "0" && remote_childs.length === 0) {
    return false;
  }
  if (!client.__ssChildTopicsSubscribed) {
    client.subscribe(APP_NAME + SYS_CHILDSCENE_STATUS + "/+");
    console.log("Subscribed to " + APP_NAME + SYS_CHILDSCENE_STATUS + "/+");
    // Reconcile once the broker confirms, so changes made before then are not missed.
    client.subscribe(APP_NAME + CMD_DATABASE, scheduleChildOverlayRefresh);
    client.__ssChildTopicsSubscribed = true;
  }
  remote_childs.forEach((e) => {
    client.publish(APP_NAME + SYS_CHILDSCENE_STATUS + "/" + e, "isConnected");
  });
  return true;
};

function scheduleChildOverlayRefresh() {
  clearTimeout(childOverlayRefreshTimer);
  childOverlayRefreshTimer = setTimeout(refreshChildSceneOverlays, 250);
}

function plotSingleton(m) {
  window.dispatchEvent(
    new CustomEvent("ss-singleton", {
      detail: { id: m.id, value: m.value, status: m.status },
    }),
  );
  if (window.ssUseReactMap) {
    return;
  }
  var $sensor = $("#sensor_" + m.id);

  $(".area", $sensor).css("fill", m.status);
  $("text.value", $sensor).text(m.value.toString());
}

function addPoly() {
  $("#svgout").addClass("adding-roi");
  adding = true;
}

function cancelAddPoly() {
  $("#svgout").removeClass("adding-roi");
  adding = false;
}

function addTripwire() {
  $("#svgout").addClass("adding-tripwire");
  adding = true;
}

function cancelAddTripwire() {
  $("#svgout").removeClass("adding-tripwire");
  adding = false;
}

function initArea(a) {
  cancelAddPoly();

  $(".autoshow").each(function () {
    var $pane = $(this).closest(".radio").find(".autoshow-pane");

    if ($(this).is(":checked")) {
      $pane.show();
    } else {
      $pane.hide();
    }
  });

  if ($(a).val() == "poly") {
    if (!$("#id_rois").val() || $("#id_rois").val() == "[]") {
      addPoly();
    }
    $(".roi").show();
  } else {
    $(".roi").hide();
  }

  if ($(a).val() == "circle") {
    $(".sensor_r").show();
  } else {
    $(".sensor_r").hide();
  }
}

function numberRois() {
  if (window.ssUseReactMap) {
    $(".form-roi").each(function (n) {
      $(this)
        .find(".roi-number")
        .text(String(n + 1));
    });
    if ($(".form-roi").length > 0) {
      $("#no-regions").hide();
    } else {
      $("#no-regions").show();
    }
    return;
  }
  if (!svgCanvas) {
    return;
  }
  var groups = svgCanvas.selectAll("g.roi");

  groups.forEach(function (e, n) {
    var id = e.attr("id");
    var title = $("#form-" + id + " input.roi-title").val();
    var text = e.select("text");

    var isNewlyCreated = title.trim() === "";

    if (isNewlyCreated) {
      if (text) {
        text.remove();
      }
    } else {
      if (text) {
        text.node.innerText = title;
      } else {
        const roi_group_points = e.select("polygon").attr("points");
        var center = polyCenter(roi_group_points);

        text = e.text(center[0], center[1], title);
      }
    }

    $("#form-" + id)
      .find(".roi-number")
      .text(String(n + 1));
  });

  if (groups.length > 0) {
    $("#no-regions").hide();
  } else {
    $("#no-regions").show();
  }
}

window.numberRois = numberRois;

function numberTripwires() {
  if (window.ssUseReactMap) {
    $(".form-tripwire").each(function (n) {
      $(this)
        .find(".tripwire-number")
        .text(String(n + 1));
    });
    if ($(".form-tripwire").length > 0) {
      $("#no-tripwires").hide();
    } else {
      $("#no-tripwires").show();
    }
    return;
  }
  if (!svgCanvas) {
    return;
  }
  var groups = svgCanvas.selectAll("g.tripwire");

  groups.forEach(function (e, n) {
    var text = e.select("text");
    var id = e.attr("id");
    var title = $("#form-" + id + " input.tripwire-title").val();
    var isNewlyCreated = title.trim() === "";

    if (isNewlyCreated) {
      if (text) {
        text.remove();
      }
    } else {
      if (text) {
        text.node.innerHTML = title;
      } else {
        var line = e.select("line");
        var mid = [
          (parseInt(line.attr("x1")) + parseInt(line.attr("x2"))) / 2,
          (parseInt(line.attr("y1")) + parseInt(line.attr("y2"))) / 2,
        ];
        text = e.text(mid[0], mid[1], title).addClass("label");
      }
    }

    $("#form-" + id)
      .find(".tripwire-number")
      .text(String(n + 1));
  });

  if (groups.length > 0) {
    $("#no-tripwires").hide();
  } else {
    $("#no-tripwires").show();
  }

  stringifyTripwires();
}

window.numberTripwires = numberTripwires;

// Turn the regions of interest into a string for saving to the database
function stringifyRois() {
  if (window.ssUseReactMap) {
    if (window.ssMap && typeof window.ssMap.flushHidden === "function") {
      window.ssMap.flushHidden();
    }
    return;
  }
  rois = [];
  var groups = svgCanvas.selectAll(".roi");

  groups.forEach(function (g) {
    var i = g.attr("id");
    var title = $("#form-" + i + " input.roi-title").val();
    var p = g.select("polygon");
    var region_uuid = i.split("_")[1];
    points = p.attr("points");

    // Back end expects array of [x,y] tuples, so compose tuples array from poly points
    var tuples = [];
    var tuple = [];

    // Convert from pixels to meters and change origin to bottom left
    points.forEach(function (point, n) {
      if (n % 2 === 0) {
        tuple = [];
        tuple[0] = parseFloat(point / scale);
      } else {
        tuple[1] = parseFloat((scene_y_max - point) / scale);
        tuples.push(tuple);
      }
    });

    var roi_sectors = [];
    var input_mins = document.querySelectorAll(
      "#form-" + i + " [class$='_min']",
    );
    for (var j = 0; j < input_mins.length; j++) {
      var sector = {};
      var color = input_mins[j].className.split("_")[0];
      sector.color = color;
      sector.color_min = parseInt(input_mins[j].value);
      roi_sectors.push(sector);
    }

    // Compose ROI entry as a polygon
    var entry = {
      title: title,
      points: tuples,
      uuid: region_uuid,
    };

    if ($("#form-" + i).length) {
      const $formElement = $("#form-" + i);
      const volumetric =
        $formElement.find(".roi-volumetric").prop("checked") || false;
      const height = parseFloat($formElement.find(".roi-height").val()) || 1.0;
      const buffer = parseFloat($formElement.find(".roi-buffer").val()) || 0.0;
      entry = {
        ...entry,
        volumetric: volumetric,
        height: height,
        buffer_size: buffer,
      };
    }

    const range_max_element = document.querySelector(
      "#form-" + i + " [class$='_max']",
    );
    if (range_max_element) {
      var range_max = parseInt(range_max_element.value);
      entry.range_max = range_max;
      entry.sectors = roi_sectors;
    }

    rois.push(entry);
  });

  // Update hidden field
  $("#id_rois").val(JSON.stringify(rois));
  try {
    window.dispatchEvent(
      new CustomEvent("ss-geometry-stringified", { detail: { kind: "rois" } }),
    );
  } catch (e) {
    /* ignore */
  }
}

window.stringifyRois = stringifyRois;

function stringifyTripwires() {
  if (window.ssUseReactMap) {
    if (window.ssMap && typeof window.ssMap.flushHidden === "function") {
      window.ssMap.flushHidden();
    }
    return;
  }
  tripwires = [];
  var groups = svgCanvas.selectAll(".tripwire");

  groups.forEach(function (g) {
    var i = g.attr("id");
    var title = $("#form-" + i + " input.tripwire-title").val();
    var l = g.select(".tripline");
    var trip_uuid = i.split("_")[1];

    // Compose tripwire entry just like polygons
    var entry = {
      title: title,
      uuid: trip_uuid,
      points: [
        pixelsToMeters(
          [l.node.x1.baseVal.value, l.node.y1.baseVal.value],
          scale,
          scene_y_max,
        ),
        pixelsToMeters(
          [l.node.x2.baseVal.value, l.node.y2.baseVal.value],
          scale,
          scene_y_max,
        ),
      ],
    };

    tripwires.push(entry);
  });

  // Update hidden field
  $("#tripwires").val(JSON.stringify(tripwires));
  try {
    window.dispatchEvent(
      new CustomEvent("ss-geometry-stringified", { detail: { kind: "trips" } }),
    );
  } catch (e) {
    /* ignore */
  }
}

window.stringifyTripwires = stringifyTripwires;

// Get the center coordinate of a polygon
function polyCenter(pts) {
  var center = [0, 0];
  var numPts = 0;

  if (typeof pts !== "undefined") {
    numPts = pts.length / 2;

    pts.forEach(function (p, i) {
      p = parseInt(p); // Force integer math :(

      if (i % 2 === 0) center[0] = center[0] + p;
      else center[1] = center[1] + p;
    });

    center[0] = parseInt(center[0] / numPts);
    center[1] = parseInt(center[1] / numPts);
  }

  return center;
}

function editPolygon(group) {
  var circles = group.selectAll("circle");
  if (editing) {
    editing = false;

    circles.forEach(function (c) {
      c.undrag();
      c.removeClass("is-handle");
    });

    stringifyRois();
  } else {
    editing = true;

    circles.forEach(function (c) {
      c.drag(move, start, stop);
      c.addClass("is-handle");
    });
  }
}

function closePolygon() {
  var group = Snap.select("g.drawPoly");
  var i = "roi_" + $(".roi-number").length;

  adding = false;
  $("#svgout").removeClass("adding-roi");

  group
    .attr("id", i)
    .removeClass("drawPoly")
    .addClass("poly roi")
    .select(".start-point")
    .removeClass("start-point");

  group.dblclick(function () {
    editPolygon(this);
  });

  if ($(".sensor").length) group.insertBefore(svgCanvas.select(".sensor"));

  points = [];
  drawing = false;

  if (!$("#map").hasClass("singletonCal")) {
    var roiFormPayload = {
      svgId: i,
      uuid: i.split("_")[1],
      title: "",
    };
    if (
      window.ssRoiEditors &&
      typeof window.ssRoiEditors.addRoi === "function"
    ) {
      window.ssRoiEditors.addRoi(roiFormPayload);
    } else {
      window.dispatchEvent(
        new CustomEvent("ss-roi-form-add", { detail: roiFormPayload }),
      );
    }

    numberRois();
  }

  stringifyRois();
}

function move(dx, dy) {
  var group = this.parent();
  var circles = group.selectAll("circle");
  group.select("polygon").remove();
  points = [];

  this.attr({
    cx: this.data("origX") + dx,
    cy: this.data("origY") + dy,
  });

  circles.forEach(function (c) {
    points.push(c.attr("cx"), c.attr("cy"));
  });

  var poly = group.polygon(points);
  poly.prependTo(poly.node.parentElement);

  var text = group.select("text");
  var center = polyCenter(points);
  if (text) {
    text.attr({
      x: center[0],
      y: center[1],
    });
  }
}

function move1(dx, dy) {
  // Circles use cx, cy instead of x, y
  if (this.type === "circle") {
    this.attr({
      cx: this.data("origX") + dx,
      cy: this.data("origY") + dy,
    });

    // Move the circle measurement area as well
    svgCanvas
      .select(".sensor_r")
      .attr("cx", this.attr("cx"))
      .attr("cy", this.attr("cy"));
  }
  // If not a circle, must be an icon image
  else {
    this.attr({
      x: this.data("origX") + dx,
      y: this.data("origY") + dy,
    });

    // Move the circle measurement area as well, centered on the icon
    svgCanvas
      .select(".sensor_r")
      .attr("cx", parseInt(this.attr("x")) + icon_size / 2)
      .attr("cy", parseInt(this.attr("y")) + icon_size / 2);
  }
}

function start() {
  dragging = true;

  if (this.type === "circle") {
    this.data("origX", parseInt(this.attr("cx")));
    this.data("origY", parseInt(this.attr("cy")));
  } else {
    this.data("origX", parseInt(this.attr("x")));
    this.data("origY", parseInt(this.attr("y")));
  }
}

function stop() {
  dragging = false;
  points = [];
}

function stop1() {
  dragging = false;

  var sensor_px = [];
  if (this.type === "circle") {
    sensor_px = [parseFloat(this.attr("cx")), parseFloat(this.attr("cy"))];
  } else {
    sensor_px = [
      parseInt(this.attr("x")) + icon_size / 2,
      parseInt(this.attr("y")) + icon_size / 2,
    ];
  }

  // Persist sensor location in meters in form fields
  var sensor_m = pixelsToMeters(sensor_px, scale, scene_y_max);
  $("#id_sensor_x").val(sensor_m[0]);
  $("#id_sensor_y").val(sensor_m[1]);
}

function dragTripwire(dx, dy) {
  var group = this.parent();
  var line = group.select("line");

  this.attr({
    cx: this.data("origX") + dx,
    cy: this.data("origY") + dy,
  });

  if (this.attr("point") == 0) {
    line.attr({
      x1: this.data("origX") + dx,
      y1: this.data("origY") + dy,
    });
  } else if (this.attr("point") == 1) {
    line.attr({
      x2: this.data("origX") + dx,
      y2: this.data("origY") + dy,
    });
  }

  updateArrow(group);
}

function startDragTripwire() {
  this.data("origX", parseInt(this.attr("cx")));
  this.data("origY", parseInt(this.attr("cy")));
}

function stopDragTripwire() {
  stringifyTripwires();
}

function newTripwire(e, index, type = "tripwire") {
  // React map owns local tripwires and child overlays.
  if (isReactMap() && (type === "tripwire" || type === "child_tripwire")) {
    return;
  }
  var i = type + "_" + index;

  if (type == "child_tripwire" && document.getElementById(i)) {
    var line = document.getElementById(i).querySelector("line");
    line.setAttribute("x1", e.points[0][0]);
    line.setAttribute("y1", e.points[0][1]);
    line.setAttribute("x2", e.points[1][0]);
    line.setAttribute("y2", e.points[1][1]);
    document
      .getElementById(i)
      .querySelectorAll("circle")
      .forEach(function (c, idx) {
        c.setAttribute("cx", e.points[idx][0]);
        c.setAttribute("cy", e.points[idx][1]);
      });
    updateArrow(svgCanvas.select("#" + i));
    var text = document.getElementById(i).querySelector("text");
    text.textContent = e.from_child_scene + " " + e.title;
  } else if (
    document.getElementById("tripwire_" + index) === null &&
    svgCanvas
  ) {
    var g = svgCanvas.group();
    if (e.title) {
      e.title = e.title.trim();
    }
    g.attr("id", i).addClass(type);

    var line = g.line(
      e.points[0][0],
      e.points[0][1],
      e.points[1][0],
      e.points[1][1],
    );
    line.addClass("tripline");

    e.points.forEach(function (p, n) {
      var cir = g.circle(p[0], p[1], radius);

      cir.attr("point", n).addClass("point_" + n);
      cir.drag(dragTripwire, startDragTripwire, stopDragTripwire);
    });

    updateArrow(g);

    if (type == "tripwire") {
      var tripPayload = {
        svgId: i,
        uuid: String(index),
        title: e.title || "",
        topic:
          APP_NAME + "/event/tripwire/" + scene_id + "/" + index + "/objects",
      };
      if (
        window.ssRoiEditors &&
        typeof window.ssRoiEditors.addTripwire === "function" &&
        (!window.ssRoiEditors.hasTripwire ||
          !window.ssRoiEditors.hasTripwire(i))
      ) {
        window.ssRoiEditors.addTripwire(tripPayload);
      } else {
        window.dispatchEvent(
          new CustomEvent("ss-tripwire-form-add", { detail: tripPayload }),
        );
      }
    } else {
      var text = g.select("text");
      text.textContent = e.from_child_scene + " " + e.title;
    }
  }
  numberTripwires();
}

// Function to get tripwire/roi form values
function getRoiValues(id, roi) {
  var cur_rois = [];
  var form_rois = document.getElementsByClassName(id);
  for (var i = 0; i < form_rois.length - 1; i++) {
    cur_rois.push(form_rois[i].value.trim());
  }
  return cur_rois;
}

window.getRoiValues = getRoiValues;

function find_duplicates(curr_roi) {
  const nameCounts = new Map();
  const duplicates = new Set();

  for (const name of curr_roi) {
    const trimmedName = name.trim();
    if (trimmedName) {
      if (nameCounts.has(trimmedName)) {
        duplicates.add(trimmedName);
      } else {
        nameCounts.set(trimmedName, 1);
      }
    }
  }

  return Array.from(duplicates);
}

function updateArrow(group) {
  var arrow = group.select(".arrow");
  var label = group.select(".label");
  var x1, x2, y1, y2;
  var l = 20; // Length of arrow in pixels
  var n = parseInt(group.attr("id").split("_")[1]);

  x1 = parseInt(group.select(".point_0").attr("cx"));
  y1 = parseInt(group.select(".point_0").attr("cy"));
  x2 = parseInt(group.select(".point_1").attr("cx"));
  y2 = parseInt(group.select(".point_1").attr("cy"));

  var v = [x2 - x1, y2 - y1];
  var magV = Math.sqrt(v[0] * v[0] + v[1] * v[1]);

  var a = [-l * (v[1] / magV), l * (v[0] / magV)];
  var mid = [x1 + (x2 - x1) / 2, y1 + (y2 - y1) / 2];

  if (arrow == null) {
    arrow = group
      .line(mid[0], mid[1], mid[0] + a[0], mid[1] + a[1])
      .addClass("arrow");
    label = group.text(mid[0] - a[0], mid[1] - a[1], "").addClass("label");
  } else {
    arrow.attr({
      x1: mid[0],
      y1: mid[1],
      x2: mid[0] + a[0],
      y2: mid[1] + a[1],
    });

    label.attr({
      x: mid[0] - a[0],
      y: mid[1] - a[1],
    });
  }
}

// Function to save roi and tripwires (React REST persist required)
async function saveRois(roi_values) {
  var duplicates = find_duplicates(roi_values);
  if (duplicates.length > 0) {
    alert(duplicates.toString() + " already exists. Try a different name");
    return;
  }
  if (typeof window.ssPersistGeometry !== "function") {
    alert("Save is unavailable — React geometry persist is not mounted.");
    return;
  }
  try {
    await window.ssPersistGeometry(roi_values);
  } catch (err) {
    console.error(err);
    alert("Failed to save regions: " + (err?.message || String(err)));
  }
}

window.saveRois = saveRois;

if (svgCanvas) {
  svgCanvas.mouseup(function (e) {
    if (window.ssUseReactMap) {
      return;
    }
    if (dragging || !adding) return;
    drawing = true;

    var thisPoint = svgPointerToScene(e);

    var circle;

    if ($("#svgout").hasClass("adding-roi")) {
      // Create group or add point to existing group
      if (!Snap.select("g.drawPoly")) {
        points = [];
        g = svgCanvas.group();
        g.addClass("drawPoly");
        circle = g
          .circle(thisPoint[0], thisPoint[1], radius)
          .addClass("start-point vertex");
      } else {
        if (Snap(e.target).hasClass("start-point")) {
          closePolygon();
          return;
        } else {
          g.select("polygon").remove();
          circle = g
            .circle(thisPoint[0], thisPoint[1], radius)
            .addClass("vertex");
        }
      }

      // Compose the polygon
      points.push(thisPoint[0], thisPoint[1]);
      var poly = g.polygon(points);

      // Reorder so the polygon is on the bottom
      poly.prependTo(poly.node.parentElement);
    }
    if ($("#svgout").hasClass("adding-tripwire")) {
      if (!Snap.select("g.drawTripwire")) {
        // This makes a tripwire 50 pixels long by default
        var defaultLength = 50;
        var tempPoints = {
          points: [
            [thisPoint[0] - defaultLength / 2, thisPoint[1]],
            [thisPoint[0] + defaultLength / 2, thisPoint[1]],
          ],
        };
        var tripwireIndex = $(".tripwire").length;

        var imageWidth = $("#svgout image")[0].width.baseVal.value;
        var imageHeight = $("#svgout image")[0].height.baseVal.value;

        // Keep tripwire from falling outside the image
        if (tempPoints.points[1][0] > imageWidth) {
          tempPoints.points[0][0] = imageWidth - defaultLength;
          tempPoints.points[1][0] = imageWidth;
        } else if (tempPoints.points[0][0] < 0) {
          tempPoints.points[0][0] = 0;
          tempPoints.points[1][0] = defaultLength;
        }

        newTripwire(tempPoints, tripwireIndex);
        adding = false;
        $("#svgout").removeClass("adding-tripwire");
      }
    }
  });
}

function drawRoi(e, index, type) {
  // React map owns local rois and child overlays.
  if (isReactMap() && (type === "roi" || type === "child_roi")) {
    return;
  }
  var i = type + "_" + index;

  if (e.title) {
    e.title = e.title.trim();
  }

  let roi_points = [];

  e.points.forEach(function (m) {
    var p = metersToPixels(m, scale, scene_y_max);
    roi_points.push(p[0], p[1]);
  });

  // Convert points array to string for comparison
  var points_string = roi_points.join(",");

  // Update the child roi if changed
  if (type == "child_roi" && document.getElementById(i)) {
    var name_text = document.getElementById(i).querySelector("#name");
    var hierarchy_text = document.getElementById(i).querySelector("#hierarchy");
    var child_polygon = document.getElementById(i).querySelector("polygon");

    if (child_polygon.getAttribute("points") != points_string) {
      child_polygon.setAttribute("points", points_string);
      document
        .getElementById(i)
        .querySelectorAll("circle")
        .forEach(function (c, i) {
          var newCenter = metersToPixels(e.points[i], scale, scene_y_max);
          c.setAttribute("cx", newCenter[0]);
          c.setAttribute("cy", newCenter[1]);
        });

      var center = polyCenter(roi_points);
      name_text.setAttribute("x", center[0]);
      name_text.setAttribute("y", center[1]);
      hierarchy_text.setAttribute("x", center[0]);
      hierarchy_text.setAttribute("y", center[1] + 15);
    }
    name_text.textContent = e.title;
    hierarchy_text.textContent = e.from_child_scene;
  } else if (document.getElementById("roi_" + index) === null && svgCanvas) {
    var g = svgCanvas.group();
    g.attr("id", i).addClass(type);

    e.points.forEach(function (m) {
      var p = metersToPixels(m, scale, scene_y_max);
      var cir = g.circle(p[0], p[1], radius).addClass("vertex");
    });

    var poly = g.polygon(roi_points);
    poly.addClass("poly");

    // Reorder so the polygon is on the bottom
    poly.prependTo(poly.node.parentElement);

    g.dblclick(function () {
      editPolygon(this);
    });

    // Set ROI before (and below) sensor circle if on sensor page
    if ($(".sensor").length) {
      g.insertBefore(svgCanvas.selectAll(".sensor")[0]);
    }

    // Hide ROI if on the calibration page and it isn't selected
    if ($("#calibrate").length && !$("#id_area_2").is(":checked")) {
      $(".roi").hide();
    }

    if (type == "roi") {
      // React scene-detail island owns editor cards (hydrated from bootstrap).
      var greenMin = 0;
      var yellowMin = 2;
      var redMin = 5;
      var rangeMax = 10;
      if (e.sectors && e.sectors.thresholds) {
        e.sectors.thresholds.forEach(function (sector) {
          if (sector.color === "green") greenMin = Number(sector.color_min);
          if (sector.color === "yellow") yellowMin = Number(sector.color_min);
          if (sector.color === "red") redMin = Number(sector.color_min);
        });
        if (e.sectors.range_max !== undefined) {
          rangeMax = Number(e.sectors.range_max);
        }
      }
      var roiPayload = {
        svgId: i,
        uuid: index,
        title: e.title || "",
        volumetric: Boolean(e.volumetric),
        height: e.height !== undefined ? Number(e.height) : 1.0,
        buffer_size: e.buffer_size !== undefined ? Number(e.buffer_size) : 0.0,
        roiType: e.type || "",
        greenMin: greenMin,
        yellowMin: yellowMin,
        redMin: redMin,
        rangeMax: rangeMax,
        topic: APP_NAME + "/event/region/" + scene_id + "/" + index + "/count",
      };
      if (
        window.ssRoiEditors &&
        typeof window.ssRoiEditors.addRoi === "function" &&
        (!window.ssRoiEditors.hasRoi || !window.ssRoiEditors.hasRoi(i))
      ) {
        window.ssRoiEditors.addRoi(roiPayload);
      } else {
        window.dispatchEvent(
          new CustomEvent("ss-roi-form-add", { detail: roiPayload }),
        );
      }
    } else {
      var center = polyCenter(roi_points);
      var nameText = g.text(center[0], center[1], e.title).attr({ id: "name" });
      var hierarchyText = g
        .text(center[0], center[1] + 15, e.from_child_scene)
        .attr({ id: "hierarchy" });
    }
    numberRois();
  }
}

/**
 * Label sits above the marker (red dot / icon). Side anchors keep long names
 * inside the map near left/right edges; top/side room comes from padded viewBox.
 */
function sensorNameAnchor(x, y) {
  var nameY = y - 14;
  var nameX = x;
  var anchor = "middle";
  var sidePad = 48;
  if (x < sidePad) {
    anchor = "start";
  } else if (scene_map_width && x > scene_map_width - sidePad) {
    anchor = "end";
  }
  return { x: nameX, y: nameY, anchor: anchor };
}

function applySensorNameAnchor(nameEl, x, y) {
  if (!nameEl) {
    return;
  }
  var a = sensorNameAnchor(x, y);
  nameEl.setAttribute("x", a.x);
  nameEl.setAttribute("y", a.y);
  nameEl.setAttribute("text-anchor", a.anchor);
  // CSS sets text-anchor on .area-group text; inline style must win.
  nameEl.style.textAnchor = a.anchor;
}

function sensorGroupCenter(groupEl) {
  if (!groupEl) {
    return null;
  }
  var icon = groupEl.querySelector("image");
  if (icon) {
    var ix = parseFloat(icon.getAttribute("x"));
    var iy = parseFloat(icon.getAttribute("y"));
    if (Number.isFinite(ix) && Number.isFinite(iy)) {
      return { x: ix + icon_size / 2, y: iy + icon_size / 2 };
    }
  }
  var circle = groupEl.querySelector("circle.sensor, circle.area");
  if (circle) {
    var cx = parseFloat(circle.getAttribute("cx"));
    var cy = parseFloat(circle.getAttribute("cy"));
    if (Number.isFinite(cx) && Number.isFinite(cy)) {
      return { x: cx, y: cy };
    }
  }
  return null;
}

function drawSensor(sensor, index, type) {
  // React map owns local sensors and child sensor overlays.
  if (isReactMap() && (type === "sensor" || type === "child_sensor")) {
    return;
  }
  var i = type + "_" + index;
  var existing = document.getElementById(i);

  if (type === "sensor" && existing) {
    // Always refresh geometry: an earlier pass may have run before
    // scene_y_max was set from the map image (default 480), which shifts
    // circles vertically by (trueHeight - 480) ≈ often ~radius in px.
    if (sensor.area === "circle" && sensorHasMapGeometry(sensor)) {
      var cp = metersToPixels(
        [Number(sensor.x), Number(sensor.y)],
        scale,
        scene_y_max,
      );
      var areaEl = existing.querySelector("circle.area, .area");
      if (areaEl) {
        areaEl.setAttribute("cx", cp[0]);
        areaEl.setAttribute("cy", cp[1]);
        if (Number.isFinite(Number(sensor.radius))) {
          areaEl.setAttribute("r", Number(sensor.radius) * scale);
        }
      }
      var marker = existing.querySelector("circle.sensor");
      if (marker) {
        marker.setAttribute("cx", cp[0]);
        marker.setAttribute("cy", cp[1]);
      }
      var valueEl = existing.querySelector("text.value");
      if (valueEl) {
        valueEl.setAttribute("x", cp[0]);
        valueEl.setAttribute("y", cp[1]);
      }
      var nameElGeom = existing.querySelector("#name");
      if (nameElGeom) {
        applySensorNameAnchor(nameElGeom, cp[0], cp[1]);
      }
    } else if (sensor.area === "poly" && sensorHasMapGeometry(sensor)) {
      var polyPts = [];
      (sensor.points || []).forEach(function (m) {
        var pp = metersToPixels(m, scale, scene_y_max);
        polyPts.push(pp[0], pp[1]);
      });
      var polyEl = existing.querySelector("polygon.area, .area");
      if (polyEl && polyPts.length >= 6) {
        polyEl.setAttribute("points", polyPts.join(","));
        var polyMid = polyCenter(polyPts);
        var valuePoly = existing.querySelector("text.value");
        if (valuePoly) {
          valuePoly.setAttribute("x", polyMid[0]);
          valuePoly.setAttribute("y", polyMid[1]);
        }
        var namePoly = existing.querySelector("#name");
        if (namePoly) {
          applySensorNameAnchor(namePoly, polyMid[0], polyMid[1]);
        }
      }
    } else {
      var nameEl = existing.querySelector("#name");
      if (nameEl && sensor.title) {
        nameEl.textContent = sensor.title;
      }
      var center = sensorGroupCenter(existing);
      if (center) {
        applySensorNameAnchor(nameEl, center.x, center.y);
      }
    }
    var nameTitle = existing.querySelector("#name");
    if (nameTitle && sensor.title) {
      nameTitle.textContent = sensor.title;
    }
    return;
  }

  if (type === "child_sensor" && existing) {
    var name_text = existing.querySelector("#name");
    var hierarchy_text = existing.querySelector("#hierarchy");
    if (Number.isFinite(sensor.x) && Number.isFinite(sensor.y)) {
      var p = metersToPixels([sensor.x, sensor.y], scale, scene_y_max);
      sensor.x = p[0];
      sensor.y = p[1];
      var sensor_circle = document.querySelector("#" + i + " > .sensor");
      sensor_circle.setAttribute("cx", sensor?.x);
      sensor_circle.setAttribute("cy", sensor?.y);
      applySensorNameAnchor(name_text, sensor.x, sensor.y);
      hierarchy_text.setAttribute("x", sensor?.x);
      hierarchy_text.setAttribute("y", sensor?.y + 15);
    }

    const areaTag =
      sensor.area === "circle"
        ? "circle"
        : sensor.area === "poly"
          ? "polygon"
          : null;
    let areaElement = document.querySelector("#" + i + " > .area");
    if (areaTag && areaElement?.tagName.toLowerCase() !== areaTag) {
      const replacement = document.createElementNS(
        "http://www.w3.org/2000/svg",
        areaTag,
      );
      replacement.classList.add("area");
      if (areaElement) {
        areaElement.replaceWith(replacement);
      } else {
        existing.appendChild(replacement);
      }
      areaElement = replacement;
    } else if (sensor.area === "scene") {
      areaElement?.remove();
      areaElement = null;
    }

    if (sensor.area === "circle") {
      areaElement.setAttribute("cx", sensor.x);
      areaElement.setAttribute("cy", sensor.y);
      areaElement.setAttribute("r", sensor.radius * scale);
    } else if (sensor.area === "poly") {
      let area_points = [];
      (sensor.points || []).forEach(function (m) {
        var p = metersToPixels(m, scale, scene_y_max);
        area_points.push(p[0], p[1]);
      });
      var points_string = area_points.join(",");
      if (areaElement.getAttribute("points") != points_string) {
        areaElement.setAttribute("points", points_string);
      }
    }
  } else if (document.getElementById("sensor_" + index) === null && svgCanvas) {
    var g = svgCanvas.group();
    g.attr("id", i).addClass("area-group");

    if (sensor.area === "circle") {
      var p = metersToPixels([sensor.x, sensor.y], scale, scene_y_max);
      sensor.x = p[0];
      sensor.y = p[1];
      sensor.radius = sensor.radius * scale;
      var circle = g.circle(sensor.x, sensor.y, sensor.radius).addClass("area");
      var text = g.text(sensor.x, sensor.y, "").addClass("value");
    } else if (sensor.area === "poly") {
      var tempPoints = [];
      (sensor.points || []).forEach(function (p) {
        p = metersToPixels(p, scale, scene_y_max);
        tempPoints.push(p[0], p[1]);
      });

      if (tempPoints.length >= 6) {
        var center = polyCenter(tempPoints);
        var poly = g.polygon(tempPoints).addClass("area");
        var text = g.text(center[0], center[1], "").addClass("value");
        if (
          sensor.x == null ||
          sensor.y == null ||
          (Number(sensor.x) === 0 && Number(sensor.y) === 0)
        ) {
          sensor.x = center[0] / scale;
          sensor.y = (scene_y_max - center[1]) / scale;
        }
      }
    }

    if ($(".sensor-icon", this).length) {
      // Circle branch already converted to pixels; poly/scene still in meters.
      if (sensor.area === "poly" || sensor.area === "scene") {
        var ip = metersToPixels([sensor.x, sensor.y], scale, scene_y_max);
        sensor.x = ip[0];
        sensor.y = ip[1];
      }
      var image = g.image(
        $(".sensor-icon", this).attr("src"),
        sensor.x - icon_size / 2,
        sensor.y - icon_size / 2,
        icon_size,
        icon_size,
      );
    } else {
      if (sensor.area === "poly" || sensor.area === "scene") {
        var p = metersToPixels([sensor.x, sensor.y], scale, scene_y_max);
        sensor.x = p[0];
        sensor.y = p[1];
      }
      var circle = g.circle(sensor.x, sensor.y, 7).addClass("sensor");
    }

    var namePos = sensorNameAnchor(sensor.x, sensor.y);
    var nameText = g
      .text(namePos.x, namePos.y, sensor.title)
      .attr({ id: "name" });
    if (nameText && nameText.node) {
      nameText.node.setAttribute("text-anchor", namePos.anchor);
      nameText.node.style.textAnchor = namePos.anchor;
    }
    var hierarchyText = g
      .text(sensor.x, sensor.y + 15, sensor.from_child_scene)
      .attr({ id: "hierarchy" });
  }
}

var roi_occupancy_values = {};

function setColorForAllROIs() {
  const all_rois = getRoiValues("form-control roi-title", "roi");
  for (var roi of all_rois) {
    roi = roi.split("_")[1];
    setROIColor(roi, roi_occupancy_values[roi] ?? 0);
  }
  // React map may not use legacy form cards — re-color every known sector key.
  Object.keys(roi_color_sectors).forEach(function (uuid) {
    setROIColor(uuid, roi_occupancy_values[uuid] ?? 0);
  });
}

// Toggle ROI/tripwire name label visibility (independent of whether the toggle UI exists on this page)
function setRoiNameVisibility(enabled) {
  $("#svgout").toggleClass("show-roi-names", enabled);
}

function setROIColor(roi_id, occupancy) {
  if (occupancy !== undefined && occupancy !== null) {
    roi_occupancy_values[roi_id] = occupancy;
  }
  var value =
    roi_occupancy_values[roi_id] !== undefined
      ? roi_occupancy_values[roi_id]
      : 0;
  // React + Snap both use id=roi_<uuid>; update every polygon so the
  // visible React layer is not skipped when Snap's hidden copy comes first.
  var polygons = document.querySelectorAll(
    "#roi_" + CSS.escape(String(roi_id)) + " polygon",
  );
  polygons.forEach(function (roi_polygon) {
    if (is_coloring_enabled) {
      var color = getColorForValue(roi_id, value, roi_color_sectors);
      roi_polygon.style.fill = color;
      roi_polygon.style.fillOpacity = "0.4";
    } else {
      roi_polygon.style.fill = "";
      roi_polygon.style.fillOpacity = "";
    }
  });
}

window.ssReapplyRoiColors = function () {
  Object.keys(roi_color_sectors).forEach(function (uuid) {
    setROIColor(uuid, roi_occupancy_values[uuid] ?? 0);
  });
};

function setSensorColor(sensor_id, value, area) {
  const sensor_area =
    area === "circle"
      ? document.querySelector(
          `#sensor_${sensor_id} circle.area, #sensor_${sensor_id} circle`,
        )
      : area === "poly"
        ? document.querySelector(
            `#sensor_${sensor_id} polygon.area, #sensor_${sensor_id} polygon`,
          )
        : null;
  if (sensor_area) {
    if (is_coloring_enabled) {
      var color = getColorForValue(sensor_id, value, singleton_color_sectors);
      sensor_area.style.fill = color;
      sensor_area.style.fillOpacity = "0.4";
    } else {
      sensor_area.style.fill = "";
      sensor_area.style.fillOpacity = "";
    }
  }
}

$(document).ready(function () {
  refreshSceneId();

  $(document).on("click", "#export-scene", async function (e) {
    e.preventDefault();
    const token = readAuthToken();
    if (!token) {
      window.alert("Scene export failed: not signed in.");
      return;
    }
    const restclient = new RESTClient(REST_URL, `Token ${token}`);
    try {
      const response = await restclient.exportScene(scene_id);
      if (response.statusCode !== 200)
        throw new Error("Failed to fetch scenes");

      const scene = response.content;
      const zip = new JSZip();

      await addSceneMaps(zip, scene);
      zip.file(scene.uid + ".json", JSON.stringify(scene, null, 2));

      // Download the zip
      const zipBlob = await zip.generateAsync({ type: "blob" });
      const link = document.createElement("a");
      link.href = URL.createObjectURL(zipBlob);
      link.download = scene.name + ".zip";
      link.click();
      URL.revokeObjectURL(link.href);
    } catch (error) {
      console.error("Error exporting scene:", error);
      window.alert(`Scene export failed: ${error.message}`);
    }
  });

  readMapGeometryFromDom();

  is_coloring_enabled = localStorage.getItem("visualize_rois") === "true";
  setRoiNameVisibility(is_coloring_enabled);

  // The React shell builds the toggle after this module loads, so bind by delegation.
  function syncColoringToggle() {
    const coloring_toggle = $("input#coloring-switch");
    if (coloring_toggle.length) {
      coloring_toggle.prop("checked", is_coloring_enabled);
      setColorForAllROIs();
    }
  }
  syncColoringToggle();

  $(document)
    .off("change.ssColoring", "input#coloring-switch")
    .on("change.ssColoring", "input#coloring-switch", function () {
      const isChecked = $(this).is(":checked");
      is_coloring_enabled = isChecked;
      localStorage.setItem("visualize_rois", isChecked);
      setRoiNameVisibility(isChecked);
      setColorForAllROIs();
    });

  // Operations to take after images are loaded (retry until scene-detail map host exists)
  function ssInitSceneMap(attempt) {
    attempt = attempt || 0;
    // Spa sets ssUseReactMap then calls again; re-seed React overlays if Snap
    // raced ahead via imagesLoaded before the React flag was set.
    if (window.__ssSceneMapInited) {
      if (isReactMap() && !window.__ssReactMapOverlaysSeeded) {
        ssRunSceneSvgInit();
      }
      return true;
    }
    // React map does not need a Snap canvas; legacy path still does.
    var mapReady =
      sceneMapDomReady() && (isReactMap() || Boolean(ensureSvgCanvas()));
    if (!mapReady) {
      if (attempt < 100) {
        window.setTimeout(function () {
          ssInitSceneMap(attempt + 1);
        }, 50);
      }
      return false;
    }
    window.__ssSceneMapInited = true;
    ssRunSceneSvgInit();
    return true;
  }
  window.ssInitSceneMap = ssInitSceneMap;

  function ssRunSceneSvgInit() {
    readMapGeometryFromDom();
    syncColoringToggle();
    // Camera calibration interface is triggered from imagesLoaded wrapper.

    var useReactMap = isReactMap();
    var assetToken = readAuthToken();
    if (assetToken) {
      var assetRestClient = new RESTClient(REST_URL, `Token ${assetToken}`);
      assetRestClient.getAssets({}).then(function (response) {
        if (response.statusCode === SUCCESS && response.content?.results) {
          response.content.results.forEach(function (asset) {
            assetMarkColors[asset.name] = asset.mark_color || "black";
          });
        }
      });
    }

    var $image = $("#map img");
    var imgEl = $image[0];
    var image_w;
    var $rois = $("#id_rois");
    var $tripwires = $("#tripwires");
    var $child_rois = $("#id_child_rois");
    var $child_tripwires = $("#child_tripwires");
    var $child_sensors = $("#child_sensors");

    var image_src = $image.attr("src");

    // Scene detail: keep SVG user units in native map pixels so metersToPixels
    // (scene.scale) stays correct. Display size is handled by fitSceneMapDisplay().
    if (
      $image.closest(".scene-map-stage").length &&
      !$("#map").hasClass("singletonCal") &&
      imgEl &&
      imgEl.naturalWidth > 0 &&
      imgEl.naturalHeight > 0
    ) {
      image_w = imgEl.naturalWidth;
      scene_y_max = imgEl.naturalHeight;
    } else if ($image.length) {
      image_w = $image.width();
      scene_y_max = $image.height();
    }

    if (Number.isFinite(image_w) && image_w > 0) {
      scene_map_width = image_w;
    }

    // React owns #svgout + child overlays; seed geometry helpers then return.
    if (useReactMap) {
      $image.remove();
      if ($rois.val()) {
        try {
          rois = JSON.parse($rois.val());
          rois.forEach(function (e) {
            var sectors = normalizeOccupancySectors(e);
            if (sectors && sectors.thresholds.length > 0) {
              roi_color_sectors[e.uuid] = sectors;
            }
          });
        } catch (err) {
          console.warn("Failed to parse local rois for React map", err);
        }
      }
      try {
        var seedRois = $child_rois.val() ? JSON.parse($child_rois.val()) : [];
        var seedTrips = $child_tripwires.val()
          ? JSON.parse($child_tripwires.val())
          : [];
        var seedSensors = $child_sensors.val()
          ? JSON.parse($child_sensors.val())
          : [];
        dispatchChildOverlays(seedRois, seedTrips, seedSensors);
      } catch (err) {
        console.warn("Failed to seed child overlays for React map", err);
        dispatchChildOverlays([], [], []);
      }
      // Hide leftover stub SVG from ensureSceneDetailDom; React mounts #svgout.
      var stub = document.getElementById("svgout-snap");
      if (!stub) {
        stub = document.querySelector(
          "svg.ss-snap-legacy:not(.ss-react-scene-map)",
        );
      }
      if (
        stub &&
        stub.id !== "svgout" &&
        !stub.classList.contains("ss-react-scene-map")
      ) {
        stub.classList.add("display-none");
        stub.setAttribute("aria-hidden", "true");
      } else if (
        stub &&
        stub.id === "svgout" &&
        !document.querySelector("svg.ss-react-scene-map")
      ) {
        // Before React mounts, keep stub for DOM contracts; hide once React is up.
        stub.classList.add("display-none");
      }
      fitSceneMapDisplay();
      setColorForAllROIs();
      window.__ssReactMapOverlaysSeeded = true;
      return;
    }

    // Legacy Snap map path
    if (!ensureSvgCanvas()) {
      return;
    }
    $image.remove();

    var snapSvg = document.getElementById("svgout");
    if (snapSvg) {
      $(snapSvg).width(image_w).height(scene_y_max);
      if (isSceneDetailMap()) {
        snapSvg.setAttribute("viewBox", sceneMapViewBox(image_w, scene_y_max));
        snapSvg.setAttribute("preserveAspectRatio", "xMidYMid meet");
      }
      $(snapSvg).show();
      ensureSvgCanvas();
    }
    if (!image_src || !svgCanvas) {
      setColorForAllROIs();
      return;
    }
    var image = svgCanvas.image(image_src, 0, 0, image_w, scene_y_max);

    fitSceneMapDisplay();

    // Add circle for singleton sensors
    if ($("#map").hasClass("singletonCal")) {
      var sensor_x = parseFloat($("#id_sensor_x").val());
      var sensor_y = parseFloat($("#id_sensor_y").val());
      // Bug in slider -- .val() doesn't work right and seems to max at 100
      var sensor_r = $("#id_sensor_r").attr("value");

      // Form fields store meters. Default to scene center if values missing.
      if (isNaN(sensor_x) || isNaN(sensor_y)) {
        var center_m = pixelsToMeters(
          [parseInt(image_w / 2), parseInt(scene_y_max / 2)],
          scale,
          scene_y_max,
        );
        sensor_x = center_m[0];
        sensor_y = center_m[1];
        $("#id_sensor_x").val(sensor_x);
        $("#id_sensor_y").val(sensor_y);
      }
      if (!sensor_r || sensor_r == "None") {
        sensor_r = parseInt(scene_y_max / 2);
      }

      var sensor_px = metersToPixels([sensor_x, sensor_y], scale, scene_y_max);
      sensor_x = sensor_px[0];
      sensor_y = sensor_px[1];

      // Set max on sensor_r slider to half of the image width
      $("#id_sensor_r").attr({
        min: 0,
        max: parseInt(image_w / 2),
        value: sensor_r,
      });

      // Add the point
      var sensor_circle = svgCanvas.circle(sensor_x, sensor_y, sensor_r);
      var sensor_icon = $("#icon").val();

      if (!sensor_icon) {
        var sensor = svgCanvas.circle(sensor_x, sensor_y, 7);
      } else {
        var sensor = svgCanvas.image(
          sensor_icon,
          sensor_x - icon_size / 2,
          sensor_y - icon_size / 2,
          icon_size,
          icon_size,
        );
      }

      sensor.addClass("is-handle sensor");
      sensor.drag(move1, start, stop1);

      sensor_circle.addClass("sensor_r");

      initArea($("input:checked"));
    }

    /* React may finish mounting cards after this; allow a late pass. */
    window.ssDrawSingletonSensors();

    // ROI Management //
    if ($rois.val()) {
      rois = [];
      tripwires = [];

      rois = JSON.parse($rois.val());
      rois.forEach(function (e, index) {
        // Under React map, skip Snap local ROI draw (CSS-hidden anyway);
        // still seed occupancy sectors for Visualize ROIs.
        if (!useReactMap) {
          drawRoi(e, e.uuid, "roi");
        }

        var sectors = normalizeOccupancySectors(e);
        if (sectors && sectors.thresholds.length > 0) {
          roi_color_sectors[e.uuid] = sectors;
        }
      });

      if ($tripwires.length) {
        tripwires = JSON.parse($tripwires.val());

        // Convert meters to pixels for displaying the tripwire
        tripwires.forEach((t) => {
          t.points[0] = metersToPixels(t.points[0], scale, scene_y_max);
          t.points[1] = metersToPixels(t.points[1], scale, scene_y_max);
        });

        if (!useReactMap) {
          tripwires.forEach(function (e, index) {
            newTripwire(e, e.uuid, "tripwire");
          });
          numberTripwires();
        }
      }

      // Initial Child ROI's //
      if ($child_rois.val()) {
        child_rois = JSON.parse($child_rois.val());
        child_tripwires = JSON.parse($child_tripwires.val());
        child_sensors = JSON.parse($child_sensors.val());
        childOverlaySnapshot = JSON.stringify({
          rois: child_rois,
          tripwires: child_tripwires,
          sensors: child_sensors,
        });

        child_rois.forEach(function (e, index) {
          drawRoi(e, e.uuid, "child_roi");
        });

        child_tripwires.forEach((t) => {
          t.points[0] = metersToPixels(t.points[0], scale, scene_y_max);
          t.points[1] = metersToPixels(t.points[1], scale, scene_y_max);
        });

        child_tripwires.forEach(function (e, index) {
          newTripwire(e, e.uuid, "child_tripwire");
        });

        child_sensors.forEach(function (e, index) {
          drawSensor(e, e.title, "child_sensor");
        });
      }

      if (!useReactMap && !$("#map").hasClass("singletonCal")) {
        numberRois();
        numberTripwires();
      }

      // Save ROI / tripwire — delegated so React toolbar remounts keep working
      $(document)
        .off("click.ssRoiSave", "#save-rois, #save-trips")
        .on("click.ssRoiSave", "#save-rois, #save-trips", function (event) {
          var values;
          if (event.target.id === "save-trips") {
            values = getRoiValues("form-control tripwire-title", "tripwire");
          } else {
            values = getRoiValues("form-control roi-title", "roi");
          }
          saveRois(values);
        });
    }

    if (!useReactMap) {
      $(document)
        .off("click.ssNewRoi", "#new-roi, #empty-new-roi")
        .on("click.ssNewRoi", "#new-roi, #empty-new-roi", function () {
          addPoly();
        });

      $(document)
        .off("click.ssNewTrip", "#new-tripwire, #empty-new-tripwire")
        .on(
          "click.ssNewTrip",
          "#new-tripwire, #empty-new-tripwire",
          function () {
            addTripwire();
          },
        );

      $(document)
        .off("click.ssRoiRemove", ".roi-remove")
        .on("click.ssRoiRemove", ".roi-remove", async function (event) {
          event.preventDefault();
          var $group = $(this).closest(".form-roi");
          var r = await ssAskConfirm(
            "Are you sure you wish to remove this ROI?",
            {
              title: "Remove region?",
              confirmLabel: "Remove",
              danger: true,
            },
          );

          if (r == true) {
            $("#" + $group.attr("for")).remove();
            $group.remove();
            numberRois();
            saveRois(getRoiValues("form-control roi-title", "roi"));
          }
        });

      $(document)
        .off("click.ssTripRemove", ".tripwire-remove")
        .on("click.ssTripRemove", ".tripwire-remove", async function (event) {
          event.preventDefault();
          var $group = $(this).closest(".form-tripwire");
          var r = await ssAskConfirm(
            "Are you sure you wish to remove this tripwire?",
            {
              title: "Remove tripwire?",
              confirmLabel: "Remove",
              danger: true,
            },
          );

          if (r == true) {
            $("#" + $group.attr("for")).remove();
            $group.remove();
            numberTripwires();
            saveRois(getRoiValues("form-control tripwire-title", "tripwire"));
          }
        });
    }

    setColorForAllROIs();
  }

  $(".content").imagesLoaded(function () {
    if (isCalibratePage()) {
      initializeCalibrationSettings();
      flushPendingCalibrationImage(window.ssMqttClient);
      window.setTimeout(function () {
        flushPendingCalibrationImage(window.ssMqttClient);
      }, 400);
    }
    ssInitSceneMap(0);
  });

  // MQTT management (see https://github.com/mqttjs/MQTT.js)
  // #broker may appear after React adopts panels — also exposed as ssEnsureMqttScene.
  // When React owns scene-detail MQTT (ssReactOwnsMqtt), skip legacy wiring.
  window.ssEnsureMqttScene = function () {
    if (window.ssReactOwnsMqtt || window.ssUseReactMap) {
      return;
    }
    if ($("#broker").length == 0) {
      return;
    }
    if (window.__ssMqttSceneReady) {
      if (
        !window.ssMqttClient &&
        sessionStorage.getItem("connectToMqtt") !== "false"
      ) {
        $("#connect").trigger("click");
      } else if (window.ssMqttClient) {
        window.ssRefreshCameraSnapshots();
      }
      return;
    }
    window.__ssMqttSceneReady = true;

    // Set broker value to the hostname of the current page
    // since broker runs on web server by default
    var host = window.location.hostname;
    var port = window.location.port;
    var broker = $("#broker").val() || "";
    var protocol = window.location.protocol;

    // If running HTTPS on a custom port, fix up the WSS connection string
    if (port && protocol == "https:") {
      broker = broker.replace("localhost", host + ":" + port);
    }
    // If running HTTPS without a port or HTTP in developer mode, fix up the host name only
    else {
      broker = broker.replace("localhost", host);
    }

    // Fix connection string for HTTP in developer mode
    if (protocol == "http:") {
      broker = broker.replace("wss:", "ws:");
      broker = broker.replace("/mqtt", ":1884");
    }

    $("#broker").val(broker);
    $("#broker-address").text(host);
    checkBrokerConnections()
      .then(() => {
        console.log("Broker connections checked");
      })
      .catch((error) => {
        console.log("An error occurred:", error);
      });
  };
  window.ssEnsureMqttScene();
  if (isCalibratePage()) {
    window.setTimeout(function () {
      if (!window.camera_calibration || !window.camera_calibration.camCanvas) {
        initializeCalibrationSettings();
      }
      flushPendingCalibrationImage(window.ssMqttClient);
    }, 800);
  }

  $("input[name='area']").on("focus change", function () {
    initArea(this);
  });

  // When slide is updated, also update svg and value in the form
  $("#id_sensor_r").on("input", function () {
    svgCanvas.select(".sensor_r").attr("r", $(this).val());
  });

  $("#redraw").on("click", function () {
    $(".roi").remove();
    addPoly();
  });

  $("#fullscreen").on("click", function () {
    var $btn = $(this);
    var $icon = $btn.find("i");
    if (fullscreen) {
      $("body").removeClass("is-map-fullscreen");
      $("#svgout").removeClass("fullscreen");
      $(".hide-fullscreen").show();
      $btn.attr({
        title: "Full screen map view",
        "aria-pressed": "false",
      });
      $icon.removeClass("bi-fullscreen-exit").addClass("bi-arrows-fullscreen");
      $btn.find(".sr-only").text("Full screen map view");
      fullscreen = false;
    } else {
      $("body").addClass("is-map-fullscreen");
      $("#svgout").addClass("fullscreen");
      $(".hide-fullscreen").hide();
      $btn.attr({
        title: "Exit full screen map view",
        "aria-pressed": "true",
      });
      $icon.removeClass("bi-arrows-fullscreen").addClass("bi-fullscreen-exit");
      $btn.find(".sr-only").text("Exit full screen map view");
      fullscreen = true;
    }
    requestAnimationFrame(function () {
      fitSceneMapDisplay();
    });
  });

  $(window).on("resize", function () {
    if (isSceneDetailMap()) {
      fitSceneMapDisplay();
    }
  });

  $(document).on("change.ssTrails", "input#show-trails", function () {
    if ($(this).is(":checked")) {
      show_trails = true;
    } else {
      show_trails = false;
      clearAllTrails();
    }
    window.dispatchEvent(
      new CustomEvent("ss-show-trails", {
        detail: { show: show_trails },
      }),
    );
  });

  $(document)
    .off("change.ssTelemetry", "input#show-telemetry")
    .on("change.ssTelemetry", "input#show-telemetry", function () {
      show_telemetry = $(this).is(":checked");
      $(".ss-scene-rate").toggleClass("telemetry-hide", !show_telemetry);
      if (!show_telemetry) {
        $("#scene-rate").text("--");
        $(".rate").text("--").addClass("telemetry-hide");
        if (
          window.ssSceneTelemetry &&
          typeof window.ssSceneTelemetry.clearRates === "function"
        ) {
          window.ssSceneTelemetry.clearRates();
        }
        if (
          window.ssSceneTelemetry &&
          typeof window.ssSceneTelemetry.setSceneRate === "function"
        ) {
          window.ssSceneTelemetry.setSceneRate("--");
        }
        window.dispatchEvent(new CustomEvent("ss-telemetry-clear"));
        document.querySelectorAll(".mark-tooltip").forEach(function (el) {
          el.classList.add("telemetry-hide");
        });
      } else {
        document.querySelectorAll(".mark-tooltip").forEach(function (el) {
          el.classList.remove("telemetry-hide");
        });
        document.querySelectorAll(".rate").forEach(function (el) {
          el.classList.add("telemetry-hide");
        });
      }
    });

  $(".form-group")
    .find("input[type=text], input[type=number], select")
    .addClass("form-control");

  $(".form-group").each(function () {
    var label = $(this).find("label").first().attr("id");

    $("input", this).attr("aria-labelledby", label);
  });
});
