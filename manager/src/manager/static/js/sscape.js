// SPDX-FileCopyrightText: (C) 2023 - 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/* global getCsrfToken, requestJson */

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
} from "/static/js/constants.js";
import {
  metersToPixels,
  pixelsToMeters,
  setMapOrigin,
  checkMqttConnection,
  updateElements,
} from "/static/js/utils.js";
import { plot } from "/static/js/marks.js";
import { setupChildScene } from "/static/js/childscene.js";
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
import {
  unionPolygons,
  bridgeRings,
  closestPointOnSegment,
  segmentIntersectsBox,
} from "/static/js/regions/polygon-geometry.js";
import {
  initRoiGroups,
  regroupRoiFields,
  roiGroupColorForKey,
} from "/static/js/regions/roi-groups.js";
import {
  initTripwireGroups,
  regroupTripwireFields,
} from "/static/js/regions/tripwire-groups.js";
import {
  roiAreaSelect,
  tripwireAreaSelect,
} from "/static/js/regions/area-select.js";
import { PTZ_AWAY_MESSAGE } from "/static/js/ptzpose.js";

var svgCanvas = Snap("#svgout");
import RESTClient from "/static/js/restclient.js";
var points, maps, rois, tripwires, child_rois, child_tripwires, child_sensors;
var childOverlayRefreshTimer;
var childOverlaySnapshot;
var dragging, drawing, adding, editing, fullscreen;
var wasDragging = false;
var g;
var radius = 5;
var scale = 30.0; // Default map scale in pixels/meter
// The single region currently in edit mode (only one may be edited at a time)
var activeEditGroup = null;
// Vertices picked with ctrl+click for merging: two on one region, then two on another
var mergeVertexSelection = [];
// Tripwire endpoint picked with ctrl+click; the next pick on another tripwire merges them
var tripwireMergePick = null;
// The tripwire being edited or moved; it is drawn above all other analytics
var activeTripwire = null;
// Max pixel distance from a polygon edge for a click to be treated as "insert a point here"
var EDGE_INSERT_THRESHOLD_PX = 15;
// Window for two right-clicks on a region to count as a double right-click
var RIGHT_DOUBLE_CLICK_MS = 400;
// Pointer movement past this is a drag, not a click
var DRAG_SLOP_PX = 2;
var scene_id = $("#scene").val();
var icon_size = 24;
var show_telemetry = false;
var show_trails = false;
var show_association_windows = false;
var scene_y_max = 480; // Scene image height in pixels
var savedElements = [];
var is_coloring_enabled = false; // Default state of the coloring feature
var roi_color_sectors = {};
var singleton_color_sectors = {};
var scene_rotation_translation_config;

points = maps = rois = tripwires = [];
dragging = drawing = adding = editing = fullscreen = false;

initRoiGroups({
  onChange: stringifyRois,
  isColoringEnabled: function () {
    return is_coloring_enabled;
  },
});

initTripwireGroups({
  onChange: stringifyTripwires,
});

const socket = io({
  path: "/api/v1/autocalibration/socket.io",
  transports: ["websocket"],
});

socket.on("connect", async () => {
  console.log("Connected to WebSocket:", socket.id);
  socket.emit("register_scene", { scene_id });
});

socket.on("calibration_result", async (notification) => {
  console.log("Calibration result received:", notification);
  // handleAutoCalibrationPose re-enables the Auto Calibrate button on both
  // success and failure so a failed attempt does not lock the user out.
  if (notification.result) {
    handleAutoCalibrationPose(notification.result);
  }
});

// Force page reload on back button press
if (window.performance && window.performance.navigation.type == 2) {
  location.reload();
}

if (window.location.href.includes("/cam/calibrate/")) {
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

async function checkBrokerConnections() {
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

  $("#connect").on("click", function () {
    console.log("Attempting to connect to " + broker.value);
    var client = mqtt.connect(broker.value);
    sessionStorage.setItem("connectToMqtt", true);

    client.on("connect", function () {
      console.log("Connected to " + broker.value);
      if ($("#topic").val() !== undefined) {
        client.subscribe($("#topic").val());
        console.log("Subscribed to " + $("#topic").val());
      }

      // PTZ cameras: follow the live pose on the calibration page.
      if ($("#ptz_calibration_version").val()) {
        client.subscribe(APP_NAME + POSITIONING_POSE + $("#sensor_id").val());
      }

      client.subscribe(APP_NAME + "/event/" + "+/" + scene_id + "/+/+");
      console.log(
        "Subscribed to " + APP_NAME + "/event/" + "+/" + scene_id + "/+/+",
      );

      if (document.getElementById("scene_children")?.value !== "0") {
        client.subscribe(APP_NAME + SYS_CHILDSCENE_STATUS + "/+");
        console.log("Subscribed to " + APP_NAME + SYS_CHILDSCENE_STATUS + "/+");
        client.subscribe(APP_NAME + CMD_DATABASE);
        var remote_childs = $("[id^='mqtt_status_remote']")
          .map((_, el) => el.id.split("_").slice(3).join("_"))
          .get();
        remote_childs.forEach((e) => {
          client.publish(
            APP_NAME + SYS_CHILDSCENE_STATUS + "/" + e,
            "isConnected",
          );
        });
      }

      $("#mqtt_status").addClass("connected");

      // Capture thumbnail snapshots
      if ($(".snapshot-image").length) {
        // Only subscribe to regular camera images if NOT on calibration page
        if (!window.location.href.includes("/cam/calibrate/")) {
          client.subscribe(APP_NAME + IMAGE_CAMERA + "+");
        }

        $(".snapshot-image").each(function () {
          client.publish($(this).attr("topic"), "getimage");
        });

        $("input#live-view").on("change", function () {
          if ($(this).is(":checked")) {
            $(".snapshot-image").each(function () {
              client.publish($(this).attr("topic"), "getimage");
            });
            $("#cameras-tab").click(); // Select the cameras tab
            $(".camera-card").addClass("live-view");
            // $(".hide-live").hide();
          } else {
            $(".camera-card").removeClass("live-view");
            // $(".hide-live").show();
          }
        });
      }
    });

    client.on("close", function () {
      $("[id^='mqtt_status']").removeClass("connected");
      $(".rate").text("--");
      $("#scene-rate").text("--");
    });

    client.on("message", function (topic, data) {
      var msg;
      try {
        msg = JSON.parse(data);
      } catch (error) {
        msg = String(data);
      }
      var img;

      if (topic === APP_NAME + CMD_DATABASE) {
        scheduleChildOverlayRefresh();
      } else if (topic.includes(DATA_REGULATED)) {
        if (show_telemetry) {
          // Show the FPS for each camera
          for (const [key, value] of Object.entries(msg.rate)) {
            document.getElementById("rate-" + key).innerText = value + " FPS";
          }

          // Show the scene controller update rate
          document.getElementById("scene-rate").innerText =
            msg.scene_rate.toFixed(1);
        }

        // Plot the marks
        plot(
          msg.objects,
          scale,
          scene_y_max,
          svgCanvas,
          show_telemetry,
          show_trails,
          show_association_windows,
        );
      } else if (topic.includes("event")) {
        var etype = topic.split("/")[2];
        if (etype == "region") {
          if (msg["metadata"]?.fromSensor == true) {
            drawSensor(
              msg["metadata"],
              msg["metadata"]["title"],
              "child_sensor",
            );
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
          trip.points[0] = metersToPixels(trip.points[0], scale, scene_y_max);
          trip.points[1] = metersToPixels(trip.points[1], scale, scene_y_max);
          newTripwire(trip, msg["metadata"]["uuid"], "child_tripwire");
        }
      } else if (topic.includes("singleton")) {
        plotSingleton(msg);
      } else if (topic.includes(IMAGE_CALIBRATE)) {
        updateCalibrationView(msg);
      } else if (topic.includes(POSITIONING_POSE)) {
        updateCalibrationPTZPose(msg);
      } else if (topic.includes(IMAGE_CAMERA)) {
        // Skip processing regular camera images on calibration page
        if (window.location.href.includes("/cam/calibrate/")) {
          return;
        }
        // Use native JS since jQuery.load() pukes on data URI's
        if ($(".snapshot-image").length) {
          var id = topic.split("camera/")[1];
          img = document.getElementById(id);
          if (img !== undefined && img !== null) {
            img.setAttribute("src", "data:image/jpeg;base64," + msg.image);
          }

          if ($("input#live-view").is(":checked")) {
            client.publish(APP_NAME + CMD_CAMERA + id, "getimage");
          }

          // If ID contains special characters, selector $("#" + id) fails
          $("[id='" + id + "']")
            .stop()
            .show()
            .css("opacity", 1)
            .animate({ opacity: 0.6 }, 5000, function () {})
            .prevAll(".cam-offline")
            .hide();
        }
      } else if (topic.includes(DATA_CAMERA)) {
        var id = topic.slice(topic.lastIndexOf("/") + 1);
        $("#rate-" + id).text(msg.rate + " FPS");
        $("#updated-" + id).text(msg.timestamp);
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

    async function refreshChildSceneOverlays() {
      const metadataUrl = document.getElementById("child_metadata_url")?.value;
      if (!metadataUrl || !svgCanvas) return;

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
        const nextTripwires = Array.isArray(data.tripwires)
          ? data.tripwires
          : [];
        const nextSensors = Array.isArray(data.sensors) ? data.sensors : [];
        const snapshot = JSON.stringify({
          rois: nextRois,
          tripwires: nextTripwires,
          sensors: nextSensors,
        });
        if (snapshot === childOverlaySnapshot) return;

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
      document
        .querySelectorAll(`#svgout g[id^="${prefix}_"]`)
        .forEach((group) => {
          if (!currentIds.has(group.id)) group.remove();
        });
      numberRois();
      numberTripwires();
    }

    function scheduleChildOverlayRefresh() {
      clearTimeout(childOverlayRefreshTimer);
      childOverlayRefreshTimer = setTimeout(refreshChildSceneOverlays, 250);
    }

    client.on("error", function (e) {
      console.log("MQTT error: " + e);
    });

    $("#disconnect").on("click", function () {
      sessionStorage.setItem("connectToMqtt", false);
      client.end();
    });

    var topic = APP_NAME + CMD_CAMERA + $("#sensor_id").val();
    $("#snapshot").on("click", function () {
      client.publish(topic, "getcalibrationimage");
    });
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
  if (camera_calibration.isPTZAwayFromHome()) {
    alert(PTZ_AWAY_MESSAGE);
    return;
  }
  if (btn) {
    btn.disabled = true;
  }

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
    if (btn) {
      btn.disabled = false;
      btn.title =
        data.message ||
        "Calibration failed. Click to calibrate the camera automatically";
    }
  } else {
    console.log("Calibration started:", data);
  }
});

function plotSingleton(m) {
  var $sensor = $("#sensor_" + m.id);

  $(".area", $sensor).css("fill", m.status);
  $("text", $sensor).text(m.value.toString());
}

function addPoly() {
  // Prevent conflicts with the region being manually drawn: exit edit mode on
  // whichever region was active and drop any in-progress vertex-merge picks.
  if (activeEditGroup) {
    exitEditMode(activeEditGroup);
  }
  clearMergeSelection();
  clearAllSelectionAreas();

  $("#svgout").addClass("adding-roi");
  adding = true;
}

function cancelAddPoly() {
  $("#svgout").removeClass("adding-roi");
  adding = false;
}

function addTripwire() {
  clearAllSelectionAreas();
  $("#svgout").addClass("adding-tripwire");
  adding = true;
}

function cancelAddTripwire() {
  $("#svgout").removeClass("adding-tripwire");
  adding = false;
}

/** Drops the selection box of both tabs; used when another tool takes over the canvas. */
function clearAllSelectionAreas() {
  roiAreaSelect.clear();
  tripwireAreaSelect.clear();
}

/** Exits whichever other canvas tool is in progress, so only one is active at a time. */
function exitOtherTools() {
  if (activeEditGroup) {
    exitEditMode(activeEditGroup);
  }
  clearMergeSelection();
  cancelAddPoly();
  cancelAddTripwire();
}

/**
 * Begin dragging out a rectangular selection area on the map, used to scope
 * the "delete" and "Suggest ROIs with OSM" actions to a sub-region of the scene.
 * Exits any other in-progress tool first, since only one can be active at a time.
 */
function startSelectArea() {
  exitOtherTools();
  tripwireAreaSelect.clear();
  roiAreaSelect.begin();
}

/**
 * Same as startSelectArea for the Tripwires tab. The two tabs keep separate
 * selections, and starting one drops the other.
 */
function startTripwireSelectArea() {
  exitOtherTools();
  roiAreaSelect.clear();
  tripwireAreaSelect.begin();
}

/** Selection area in scene-local meters, or null if none is active. Used to scope OSM ROI generation. */
function getSelectionBoundsMeters() {
  return roiAreaSelect.boundsToMeters(scale, scene_y_max);
}

/** Tripwire-tab selection area in scene-local meters, or null if none is active. */
function getTripwireSelectionBoundsMeters() {
  return tripwireAreaSelect.boundsToMeters(scale, scene_y_max);
}

/** Drops the Regions-tab selection box; used by the OSM ROI generator after it consumed it. */
function clearSelectionArea() {
  roiAreaSelect.clear();
}

/** Drops the Tripwires-tab selection box; used by the OSM tripwire generator after it consumed it. */
function clearTripwireSelectionArea() {
  tripwireAreaSelect.clear();
}

/**
 * Delete every ROI whose centroid falls inside the current selection area
 * (bound to the Backspace key). No-op if there is no active selection.
 */
function deleteRoisInSelection() {
  var bounds = roiAreaSelect.getBoundsPx();
  if (!bounds) return;

  var matched = [];

  svgCanvas.selectAll(".roi").forEach(function (group) {
    var center = polyCenter(flattenVertexPoints(group));
    // shortcut: centroid-in-box test, not full polygon/rectangle intersection;
    // upgrade if large ROIs that only partially overlap the box should match too.
    if (
      center[0] >= bounds.minX &&
      center[0] <= bounds.maxX &&
      center[1] >= bounds.minY &&
      center[1] <= bounds.maxY
    ) {
      matched.push(group);
    }
  });

  if (matched.length === 0) {
    clearSelectionArea();
    return;
  }

  if (confirm("Delete " + matched.length + " ROI(s) in the selected area?")) {
    matched.forEach(handleRegionDelete);
  }
  clearSelectionArea();
}

/**
 * Build a rectangular ROI matching the current selection box, using the same
 * finish-up path as manually drawn regions (closePolygon). No-op if there's
 * no active selection.
 */
function createRoiFromSelection() {
  var b = roiAreaSelect.getBoundsPx();
  if (!b) return;
  if (activeEditGroup) {
    exitEditMode(activeEditGroup);
  }
  clearMergeSelection();

  var corners = [
    [b.minX, b.minY],
    [b.maxX, b.minY],
    [b.maxX, b.maxY],
    [b.minX, b.maxY],
  ];

  points = [];
  g = svgCanvas.group();
  g.addClass("drawPoly");
  corners.forEach(function (corner, i) {
    points.push(corner[0], corner[1]);
    g.circle(corner[0], corner[1], radius).addClass(
      i === 0 ? "start-point vertex" : "vertex",
    );
  });
  g.polygon(points);

  clearSelectionArea();
  closePolygon();
}

/**
 * Delete every tripwire that touches the current Tripwires-tab selection area
 * (bound to the Backspace key). A tripwire is in the selection when its segment
 * intersects the box, the same rule the server uses to scope OSM suggestions;
 * unlike ROIs, whose centers are tested. Hidden (deselected) groups are skipped.
 * The removal is staged, like the double right-click: it is saved with the form.
 */
function deleteTripwiresInSelection() {
  var bounds = tripwireAreaSelect.getBoundsPx();
  if (!bounds) return;

  var matched = [];

  svgCanvas.selectAll(".tripwire").forEach(function (group) {
    if (group.data("deselected")) return;

    var line = group.select(".tripline").node;
    var start = [line.x1.baseVal.value, line.y1.baseVal.value];
    var end = [line.x2.baseVal.value, line.y2.baseVal.value];
    if (segmentIntersectsBox(start, end, bounds)) {
      matched.push(group);
    }
  });

  if (
    matched.length > 0 &&
    confirm("Delete " + matched.length + " tripwire(s) in the selected area?")
  ) {
    matched.forEach(function (group) {
      removeTripwireLocal(group.attr("id"));
    });
  }
  tripwireAreaSelect.clear();
}

// Backspace deletes what is inside the selection of the active tab: tripwires on
// the Tripwires tab, ROIs elsewhere. Ignored while typing in a form field so it
// doesn't hijack normal text editing.
document.addEventListener("keydown", function (e) {
  if (e.key !== "Backspace") return;

  var onTripwiresTab = $("#trips").hasClass("active");
  var areaSelect = onTripwiresTab ? tripwireAreaSelect : roiAreaSelect;
  if (!areaSelect.getBoundsPx()) return;

  var tag = (document.activeElement && document.activeElement.tagName) || "";
  if (
    tag === "INPUT" ||
    tag === "TEXTAREA" ||
    (document.activeElement && document.activeElement.isContentEditable)
  ) {
    return;
  }

  e.preventDefault();
  if (onTripwiresTab) {
    deleteTripwiresInSelection();
  } else {
    deleteRoisInSelection();
  }
});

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

  regroupRoiFields();
  numberTabs();
}

/**
 * Remove a tripwire from the canvas and the form, without saving: the removal is
 * staged like handleRegionDelete's and only persists with "Save Regions and
 * Tripwires". Used by the double right-click and the Tripwires-tab selection delete.
 */
function removeTripwireLocal(id) {
  var group = svgCanvas.select("#" + id);
  if (group && activeTripwire && activeTripwire.node === group.node) {
    activeTripwire = null;
  }

  $("#" + id).remove();
  $("#form-" + id).remove();
  clearMergeSelection();
  // Renumbers and re-stringifies the hidden #tripwires field
  numberTripwires();
}

/**
 * Trash-button removal (the caller has already confirmed): saves the scene right
 * away, unlike the staged gesture above.
 */
function deleteTripwire(id) {
  var isProposal = $("#form-" + id).hasClass("proposed-tripwire");

  removeTripwireLocal(id);
  // Removing an unsaved OSM proposal must not persist the other staged proposals.
  if (!isProposal) {
    saveRois(getRoiValues("form-control tripwire-title", "tripwire"));
  }
}

function numberTripwires() {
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
        text.node.textContent = title;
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

  regroupTripwireFields();
  stringifyTripwires();
  numberTabs();
}

// Show number of child cards in a tab
function numberTabs() {
  $(".show-count").each(function () {
    var numCards = $(".count-item", $(this).closest("a").attr("href")).length;
    $(this).text("(" + numCards + ")");
  });
}

// Turn the regions of interest into a string for saving to the database
function stringifyRois() {
  rois = [];
  var groups = svgCanvas.selectAll(".roi");

  groups.forEach(function (g) {
    // A hidden (deselected type group) OSM suggestion that was never saved is
    // dropped; hidden regions that already exist are still saved, not deleted.
    if (g.data("deselected") && g.data("osm_derived")) {
      return;
    }

    var i = g.attr("id");
    var title = $("#form-" + i + " input").val();
    var p = g.select("polygon");
    var region_uuid = i.split("_")[1];
    points = p.attr("points");

    // Back end expects array of [x,y] tuples, so compose tuples array from poly points
    var tuples = [];
    var tuple = [];

    // Convert from pixels to meters and change origin to bottom left
    points.forEach(function (point, n) {
      if (n % 2 === 0) {
        tuple = [point];
      } else {
        tuple.push(point);
        tuples.push(pixelsToMeters(tuple, scale, scene_y_max));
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

    // Get ROI type if present
    const typeElement = document.querySelector("#form-" + i + " .roi-type");
    if (typeElement) {
      entry.type = typeElement.value || "";
    }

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

    // Include osm_derived flag if this ROI was generated from OSM
    if (g.data("osm_derived")) {
      entry.osm_derived = true;
    }

    rois.push(entry);
  });

  // Update hidden field
  $("#id_rois").val(JSON.stringify(rois));
}

function stringifyTripwires() {
  tripwires = [];
  var groups = svgCanvas.selectAll(".tripwire");

  groups.forEach(function (g) {
    // Tripwires in a deselected group are left out of the payload, so saving
    // removes them from the scene (saved and proposed alike). Deliberate, and
    // unlike ROIs, which keep saved regions when hidden (see stringifyRois).
    if (g.data("deselected")) {
      return;
    }

    var i = g.attr("id");
    var title = $("#form-" + i + " input").val();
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

    // Tripwire type; the input is only present on the superuser form
    const typeElement = document.querySelector(
      "#form-" + i + " .tripwire-type",
    );
    if (typeElement) {
      entry.type = typeElement.value.trim();
    }

    tripwires.push(entry);
  });

  // Update hidden field
  $("#tripwires").val(JSON.stringify(tripwires));
}

/**
 * Draw an OSM-derived tripwire proposal from scene-local meter points.
 * Proposals are staged like any other tripwire and only persist on Save.
 */
function drawOsmTripwire(entry) {
  var points = entry.points.map(function (p) {
    return metersToPixels(p, scale, scene_y_max);
  });
  newTripwire(
    { title: entry.name, points: points, type: entry.type },
    entry.uuid,
    "tripwire",
  );

  var group = Snap.select("#tripwire_" + entry.uuid);
  if (!group) return;
  group.addClass("proposed-tripwire");
  group.data("osm_derived", true);
  $("#form-tripwire_" + entry.uuid).addClass("proposed-tripwire");
}

function stringifySingletonColorRange() {
  let color_ranges = [];

  var input_min = document.querySelectorAll(
    "#singleton_sectors > input[id$='_min']",
  );

  for (const input_ele of input_min) {
    color_ranges.push({
      color: input_ele.className.split("_")[0],
      color_min: parseInt(input_ele.value),
    });
  }

  const range_max_value = document.getElementById("range_max").value;
  const range_max = parseInt(range_max_value);

  color_ranges.push({
    range_max: range_max,
  });

  $("#id_sectors").val(JSON.stringify(color_ranges));
}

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

/**
 * Select a region for editing. Only one region may be edited at a time:
 * entering edit mode on a group exits it on whichever other group was active.
 */
function editPolygon(group) {
  if (group.data("editing")) return;

  if (activeTripwire) deselectTripwire();
  if (activeEditGroup && activeEditGroup.node !== group.node) {
    exitEditMode(activeEditGroup);
  }

  enterEditMode(group);
  stringifyRois();
}

function enterEditMode(group) {
  group.data("editing", true);
  activeEditGroup = group;
  editing = true;

  // Bring the selected region to the front (among other regions) so its
  // vertices/edges stay reachable, without covering sensor markers (which
  // must stay on top per the layering drawRoi() establishes on creation)
  var firstSensor = svgCanvas.selectAll(".sensor")[0];
  if (firstSensor) {
    group.insertBefore(firstSensor);
  } else {
    group.appendTo(group.parent());
  }

  group.selectAll("circle").forEach(function (c) {
    bindVertexHandlers(group, c);
  });
}

function exitEditMode(group) {
  group.selectAll("circle").forEach(unbindVertexHandlers);

  group.data("editing", false);
  if (activeEditGroup && activeEditGroup.node === group.node) {
    activeEditGroup = null;
  }
  editing = false;
}

function bindVertexHandlers(group, circle) {
  circle.addClass("is-handle");
  circle.drag(move, start, stop);

  circle.click(function (evt) {
    if (!evt.ctrlKey && !evt.metaKey) return;
    evt.stopPropagation();
    if (wasDragging) return;
    handleVertexMergeClick(group, circle);
  });

  var onContextMenu = function (evt) {
    evt.preventDefault();
    evt.stopPropagation(); // Don't count toward the region's double right-click
    if (wasDragging) return;
    handleVertexDelete(circle, group);
  };
  circle.node.addEventListener("contextmenu", onContextMenu);
  circle.data("onContextMenu", onContextMenu);
}

/** Vertices stay in the DOM but invisible outside edit mode, so unbind to keep them inert. */
function unbindVertexHandlers(circle) {
  circle.undrag();
  circle.unclick();
  circle.removeClass("is-handle");

  var onContextMenu = circle.data("onContextMenu");
  if (onContextMenu) {
    circle.node.removeEventListener("contextmenu", onContextMenu);
    circle.removeData("onContextMenu");
  }
}

/**
 * Bind the polygon body handlers, for the region's lifetime:
 *   single click -> select/edit (or insert a point when near an edge while editing),
 *   double right click -> delete the region.
 */
function bindPolygonClickHandler(group, poly) {
  if (!poly) return;

  poly.click(function (evt) {
    evt.stopPropagation();

    var closest = group.data("editing")
      ? findClosestEdgePoint(group, evt)
      : null;
    if (closest && closest.distance <= EDGE_INSERT_THRESHOLD_PX) {
      insertVertexOnEdge(group, closest);
    } else {
      editPolygon(group);
    }
  });

  poly.node.addEventListener("contextmenu", function (evt) {
    evt.preventDefault();
    evt.stopPropagation();

    var now = Date.now();
    if (now - (group.data("lastRightClick") || 0) <= RIGHT_DOUBLE_CLICK_MS) {
      group.removeData("lastRightClick");
      handleRegionDelete(group);
      return;
    }

    group.data("lastRightClick", now);
  });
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

  bindPolygonClickHandler(group, group.select("polygon"));

  if ($(".sensor").length) group.insertBefore(svgCanvas.select(".sensor"));

  points = [];
  drawing = false;

  if (!$("#map").hasClass("singletonCal")) {
    $("#roi-template")
      .clone(true)
      .removeAttr("id")
      .attr("id", "form-" + i)
      .attr("for", i)
      .appendTo("#roi-fields");

    numberRois();
  }

  stringifyRois();
}

/** Map image extent in pixels, or null if the image isn't rendered yet. */
function mapBoundsPx() {
  var image = $("#svgout image")[0];
  if (!image) return null;

  return {
    width: image.width.baseVal.value,
    height: image.height.baseVal.value,
  };
}

/**
 * Clamp a point to the map image. Region vertices outside the map can't be
 * clicked, which would put parts of a region beyond the user's control.
 */
function clampPointToMap(x, y) {
  var bounds = mapBoundsPx();
  if (!bounds) return [x, y];

  return [
    Math.min(Math.max(x, 0), bounds.width),
    Math.min(Math.max(y, 0), bounds.height),
  ];
}

function move(dx, dy) {
  var group = this.parent();
  var clamped = clampPointToMap(
    this.data("origX") + dx,
    this.data("origY") + dy,
  );

  if (Math.abs(dx) > DRAG_SLOP_PX || Math.abs(dy) > DRAG_SLOP_PX) {
    wasDragging = true;
  }

  this.attr({
    cx: clamped[0],
    cy: clamped[1],
  });

  rebuildPolygon(group);
  updateRegionLabel(group);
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
  wasDragging = false;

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
  // wasDragging is set by move(); clear it once the ensuing click has been handled
  setTimeout(function () {
    wasDragging = false;
  }, 10);
  points = [];
}

/**
 * Remove a single vertex (right-clicked). Guards against false positives after a
 * drag, and falls back to deleting the region when too few vertices would remain.
 */
function handleVertexDelete(circle, group) {
  // Guard: don't delete if we just finished dragging this vertex
  if (wasDragging) {
    return;
  }

  var circleCount = group.selectAll("circle").length;

  // If removing this vertex would leave < 3 points, delete the entire region instead
  if (circleCount <= 3) {
    handleRegionDelete(group);
    return;
  }

  // Remove the clicked circle from the DOM
  circle.remove();

  rebuildPolygon(group);
  updateRegionLabel(group);

  // Sync the hidden #id_rois field (local update only, no form submission)
  stringifyRois();
}

/**
 * Handle whole-region deletion (used by both polygon-click and vertex-underflow paths).
 * Removes SVG group and form row, updates numbering and hidden field.
 */
function handleRegionDelete(group) {
  var groupId = group.attr("id");

  dropMergeSelectionsFor(group);

  // Remove SVG group
  group.remove();

  // Remove corresponding form row
  var formRow = $("#form-" + groupId);
  if (formRow.length) {
    formRow.remove();
  }

  // Update numbering and sync hidden field (local update only)
  numberRois();
  stringifyRois();
}

/**
 * Rebuild a region's <polygon> from its current circle vertices (in DOM order).
 * Replacing the element drops its click listener, so the body click handler
 * (merge / edge-insert / delete) is re-bound. Preserve the polygon's inline
 * stroke and fill styles so the region color is maintained across vertex edits.
 */
function rebuildPolygon(group) {
  var oldPoly = group.select("polygon");
  var stroke = oldPoly ? oldPoly.node.style.stroke : "";
  var fill = oldPoly ? oldPoly.node.style.fill : "";
  if (oldPoly) oldPoly.remove();

  var poly = group.polygon(flattenVertexPoints(group));
  poly.prependTo(poly.node.parentElement);
  if (stroke) poly.node.style.stroke = stroke;
  if (fill) poly.node.style.fill = fill;

  bindPolygonClickHandler(group, poly);

  return poly;
}

/** Vertex centers of a region, as [[x, y], ...] in DOM (winding) order. */
function vertexPoints(group) {
  var pts = [];
  group.selectAll("circle").forEach(function (c) {
    pts.push([parseFloat(c.attr("cx")), parseFloat(c.attr("cy"))]);
  });
  return pts;
}

/** Same as vertexPoints(), flattened to [x1, y1, x2, y2, ...] for <polygon>. */
function flattenVertexPoints(group) {
  var flat = [];
  vertexPoints(group).forEach(function (p) {
    flat.push(p[0], p[1]);
  });
  return flat;
}

/** Re-center a region's name label on its current vertices. */
function updateRegionLabel(group) {
  var text = group.select("text");
  if (!text) return;

  var center = polyCenter(flattenVertexPoints(group));
  text.attr({
    x: center[0],
    y: center[1],
  });
}

/**
 * Ctrl+click vertex selection for merging: pick two vertices on one region, then
 * two on another. The picked pairs mark where each outline opens up; the regions
 * are then joined along those openings into one continuous outline.
 */
function handleVertexMergeClick(group, circle) {
  if (!group.hasClass("roi")) return;

  for (var i = 0; i < mergeVertexSelection.length; i++) {
    if (mergeVertexSelection[i].circle.node === circle.node) {
      mergeVertexSelection[i].circle.removeClass("merge-vertex");
      mergeVertexSelection.splice(i, 1);
      return;
    }
  }

  if (mergeVertexSelection.length >= 4) return;

  // Picks 1-2 must share a region; picks 3-4 must share a different one
  var expectedGroup = null;
  if (mergeVertexSelection.length === 1) {
    expectedGroup = mergeVertexSelection[0].group;
  } else if (mergeVertexSelection.length === 3) {
    expectedGroup = mergeVertexSelection[2].group;
  }
  if (expectedGroup && expectedGroup.node !== group.node) return;

  if (
    mergeVertexSelection.length === 2 &&
    mergeVertexSelection[0].group.node === group.node
  ) {
    return;
  }

  mergeVertexSelection.push({ group: group, circle: circle });
  circle.addClass("merge-vertex");

  if (mergeVertexSelection.length === 4) {
    mergeSelectedVertices();
  }
}

function clearMergeSelection() {
  mergeVertexSelection.forEach(function (sel) {
    sel.circle.removeClass("merge-vertex");
  });
  mergeVertexSelection = [];

  if (tripwireMergePick) {
    tripwireMergePick.removeClass("merge-vertex");
    tripwireMergePick = null;
  }
}

/** Whether a click target belongs to a tripwire (its line or an endpoint). */
function isTripwireElement(node) {
  return !!(node && node.closest && node.closest(".tripwire"));
}

/** Endpoint of a tripwire other than pick's group, under the pointer; null if none. */
function otherTripwirePointAt(evt, pick) {
  var pickGroup = pick.parent().node;
  var hits = document.elementsFromPoint(evt.clientX, evt.clientY);
  for (var i = 0; i < hits.length; i++) {
    var group = hits[i].parentNode;
    if (
      hits[i].tagName === "circle" &&
      group &&
      group !== pickGroup &&
      group.classList.contains("tripwire")
    ) {
      return Snap(hits[i]);
    }
  }
  return null;
}

/** Ctrl+click an endpoint of one tripwire, then an endpoint of another, to merge them. */
function handleTripwireMergeClick(circle) {
  var first = tripwireMergePick;

  if (first && first.node === circle.node) {
    clearMergeSelection();
    return;
  }
  if (!first) {
    tripwireMergePick = circle;
    circle.addClass("merge-vertex");
    return;
  }
  // Both picks must be on different tripwires
  if (first.parent().node === circle.parent().node) return;

  clearMergeSelection();
  mergeTripwires(first, circle);
}

/**
 * Join two tripwires at their picked endpoints: the picked endpoints are dropped and
 * the remaining endpoints are connected. The first tripwire keeps its form row; the
 * second is removed.
 */
function mergeTripwires(pickA, pickB) {
  var groupA = pickA.parent();
  var groupB = pickB.parent();
  var keepA = groupA.select(
    pickA.hasClass("point_0") ? ".point_1" : ".point_0",
  );
  var keepB = groupB.select(
    pickB.hasClass("point_0") ? ".point_1" : ".point_0",
  );
  var removedId = groupB.attr("id");

  pickA.remove();
  groupA.node.appendChild(keepB.node);
  [keepA, keepB].forEach(function (c, idx) {
    c.removeClass("point_0");
    c.removeClass("point_1");
    c.attr("point", idx).addClass("point_" + idx);
  });

  groupB.remove();
  $("#form-" + removedId).remove();

  syncTripwireLine(groupA);
  updateArrow(groupA);
  numberTripwires();
}

function dropMergeSelectionsFor(group) {
  mergeVertexSelection = mergeVertexSelection.filter(function (sel) {
    if (sel.group.node !== group.node) return true;
    sel.circle.removeClass("merge-vertex");
    return false;
  });
}

/** Position of a circle within its region's vertex ring, or -1. */
function vertexIndex(group, circle) {
  var index = -1;
  var i = 0;
  group.selectAll("circle").forEach(function (c) {
    if (c.node === circle.node) index = i;
    i++;
  });
  return index;
}

/**
 * Join the two selected regions into one continuous region. The first region
 * keeps its form row (name, settings); the second is removed.
 */
function mergeSelectedVertices() {
  var groupA = mergeVertexSelection[0].group;
  var groupB = mergeVertexSelection[2].group;
  var A = vertexPoints(groupA);
  var B = vertexPoints(groupB);

  var ring = unionPolygons(A, B);

  // Overlapping outlines can't be bridged without self-intersecting, so they are
  // unioned above; separated ones are joined at the picked vertices instead.
  if (!ring) {
    ring = bridgeRings(
      A,
      vertexIndex(groupA, mergeVertexSelection[0].circle),
      vertexIndex(groupA, mergeVertexSelection[1].circle),
      B,
      vertexIndex(groupB, mergeVertexSelection[2].circle),
      vertexIndex(groupB, mergeVertexSelection[3].circle),
    );
  }

  clearMergeSelection();

  if (!ring) {
    alert(
      "Those regions can't be joined into one shape. If they are apart, pick the " +
        "vertices on the sides that face each other.",
    );
    return;
  }

  if (groupA.data("editing")) exitEditMode(groupA);
  if (groupB.data("editing")) exitEditMode(groupB);

  groupA.selectAll("circle").forEach(function (c) {
    c.remove();
  });
  ring.forEach(function (p) {
    groupA.circle(p[0], p[1], radius).addClass("vertex");
  });

  handleRegionDelete(groupB);

  rebuildPolygon(groupA);
  updateRegionLabel(groupA);

  numberRois();
  stringifyRois();
}

/**
 * Insert a new, draggable vertex at the clicked point on the polygon boundary,
 * directly after the preceding vertex in winding order.
 */
function insertVertexOnEdge(group, closest) {
  var clamped = clampPointToMap(closest.point[0], closest.point[1]);
  var newCircle = group
    .circle(clamped[0], clamped[1], radius)
    .addClass("vertex");

  newCircle.insertAfter(closest.before);
  bindVertexHandlers(group, newCircle);

  rebuildPolygon(group);
  stringifyRois();
}

/**
 * Find the point on the polygon's boundary (nearest edge segment) closest to a click.
 * Returns {point: [x, y], before: <circle preceding this edge>, distance} or null.
 */
function findClosestEdgePoint(group, evt) {
  var circleArr = [];
  group.selectAll("circle").forEach(function (c) {
    circleArr.push(c);
  });

  if (circleArr.length < 2) return null;

  var offset = $("#svgout").offset();
  var clickPoint = [evt.pageX - offset.left, evt.pageY - offset.top];

  var closest = null;

  circleArr.forEach(function (circle, i) {
    var next = circleArr[(i + 1) % circleArr.length];
    var a = [parseFloat(circle.attr("cx")), parseFloat(circle.attr("cy"))];
    var b = [parseFloat(next.attr("cx")), parseFloat(next.attr("cy"))];
    var projected = closestPointOnSegment(clickPoint, a, b);
    var dx = clickPoint[0] - projected[0];
    var dy = clickPoint[1] - projected[1];
    var distance = Math.sqrt(dx * dx + dy * dy);

    if (!closest || distance < closest.distance) {
      closest = { point: projected, before: circle, distance: distance };
    }
  });

  return closest;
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

  this.attr({
    cx: this.data("origX") + dx,
    cy: this.data("origY") + dy,
  });

  syncTripwireLine(group);
  updateArrow(group);
}

/**
 * Copy the endpoint circle positions onto the visible tripwire line and its
 * wide hit line, so both always match the handles.
 */
function syncTripwireLine(group) {
  var p0 = group.select(".point_0");
  var p1 = group.select(".point_1");
  group.selectAll(".tripline, .tripline-hit").forEach(function (l) {
    l.attr({
      x1: p0.attr("cx"),
      y1: p0.attr("cy"),
      x2: p1.attr("cx"),
      y2: p1.attr("cy"),
    });
  });
}

/** Moves a group to the top after the mouse gesture; moving it on mousedown cancels its click. */
function raiseAfterGesture(group) {
  document.addEventListener(
    "mouseup",
    function () {
      setTimeout(function () {
        if (group.node.parentNode) group.appendTo(svgCanvas);
      }, 0);
    },
    { once: true },
  );
}

/** Select a tripwire: it moves above all other analytics and any region leaves edit mode. */
function selectTripwire(group) {
  if (!tripwireMergePick) clearMergeSelection();
  if (activeEditGroup) {
    exitEditMode(activeEditGroup);
    stringifyRois();
  }
  activeTripwire = group;
  raiseAfterGesture(group);
}

function deselectTripwire() {
  activeTripwire = null;
  clearMergeSelection();
}

function startDragTripwireBody() {
  var group = this.parent();
  selectTripwire(group);
  ["point_0", "point_1"].forEach(function (cls) {
    var c = group.select("." + cls);
    c.data("origX", parseFloat(c.attr("cx")));
    c.data("origY", parseFloat(c.attr("cy")));
  });
}

// Dragging the line between the two endpoints moves the whole tripwire
function dragTripwireBody(dx, dy) {
  var group = this.parent();
  ["point_0", "point_1"].forEach(function (cls) {
    var c = group.select("." + cls);
    c.attr({
      cx: c.data("origX") + dx,
      cy: c.data("origY") + dy,
    });
  });

  syncTripwireLine(group);
  updateArrow(group);
}

function startDragTripwire() {
  selectTripwire(this.parent());
  this.data("origX", parseInt(this.attr("cx")));
  this.data("origY", parseInt(this.attr("cy")));
}

function stopDragTripwire() {
  stringifyTripwires();
}

function newTripwire(e, index, type = "tripwire") {
  var i = type + "_" + index;

  if (type == "child_tripwire" && document.getElementById(i)) {
    document
      .getElementById(i)
      .querySelectorAll("circle")
      .forEach(function (c, idx) {
        c.setAttribute("cx", e.points[idx][0]);
        c.setAttribute("cy", e.points[idx][1]);
      });
    syncTripwireLine(svgCanvas.select("#" + i));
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

    // Wide transparent line on top of the visible one so the whole tripwire is easy to grab
    var hit = g.line(
      e.points[0][0],
      e.points[0][1],
      e.points[1][0],
      e.points[1][1],
    );
    hit.addClass("tripline-hit");
    hit.drag(dragTripwireBody, startDragTripwireBody, stopDragTripwire);

    e.points.forEach(function (p, n) {
      var cir = g.circle(p[0], p[1], radius);

      cir.attr("point", n).addClass("point_" + n);
      cir.drag(dragTripwire, startDragTripwire, stopDragTripwire);

      if (type == "tripwire") {
        cir.click(function (evt) {
          if (!evt.ctrlKey && !evt.metaKey) return;
          evt.stopPropagation();
          var other =
            tripwireMergePick && otherTripwirePointAt(evt, tripwireMergePick);
          handleTripwireMergeClick(other || cir);
        });
      }
    });

    updateArrow(g);

    if (type == "tripwire") {
      var lastRightClick = 0;
      g.node.addEventListener("contextmenu", function (evt) {
        evt.preventDefault();
        evt.stopPropagation();

        var now = Date.now();
        if (now - lastRightClick <= RIGHT_DOUBLE_CLICK_MS) {
          // Staged removal, saved only with the form (the trash button saves at once)
          removeTripwireLocal(i);
          return;
        }
        lastRightClick = now;
      });

      $("#tripwire-template")
        .clone(true)
        .attr({
          id: "form-" + i,
          for: i,
        })
        .appendTo("#tripwire-fields")
        .find("input.tripwire-title")
        .val(e.title)
        .attr({
          id: "input-" + i,
          "aria-labelledby": "label-" + i,
        })
        .closest(".input-group")
        .find("label")
        .attr({
          id: "label-" + i,
          for: "input-" + i,
        })
        .closest(".form-tripwire")
        .find(".topic")
        .text(
          APP_NAME + "/event/tripwire/" + scene_id + "/" + index + "/objects",
        );

      if (e.type !== undefined) {
        $("#form-" + i)
          .find(".tripwire-type")
          .val(e.type);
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

function removeFormElementsForUI(id) {
  id = id + "_wrapper";
  if (document.getElementById(id)) {
    savedElements.push(document.getElementById(id));
    document.getElementById(id).remove();
  }
}

function toggleAsset3D() {
  var model3D = $("#id_model_3d").val();
  var hasAsset = $("#model_3d_wrapper").find("a").length;

  var assetForm =
    document.getElementById("asset_create_form") ||
    document.getElementById("asset_update_form");
  var saveButton = document.getElementById("save_asset");
  saveButton.remove();
  savedElements.push(saveButton);
  savedElements.forEach((element) => {
    assetForm.append(element);
  });
  savedElements = [];

  var asset_fields_with_no_model = ["mark_color"];
  var asset_fields_with_model = [
    "scale",
    "rotation_x",
    "rotation_y",
    "rotation_z",
    "translation_x",
    "translation_y",
    "translation_z",
  ];

  if (model3D || hasAsset) {
    asset_fields_with_no_model.map(removeFormElementsForUI);
    updateElements(
      asset_fields_with_model.map((v) => "id_" + v),
      "required",
      true,
    );
  } else {
    asset_fields_with_model.map(removeFormElementsForUI);
    updateElements(
      asset_fields_with_no_model.map((v) => "id_" + v),
      "required",
      true,
    );
  }
}

function addSavedCalibrationFields() {
  var sceneUpdateForm = document.getElementById("scene_update_form");
  var saveButton = document.getElementById("save_scene_updates");
  saveButton.remove();
  savedElements.push(saveButton);
  savedElements.forEach((element) => {
    sceneUpdateForm.append(element);
  });
  savedElements = [];
}

function setupCalibrationType() {
  var calibrationType = $("#id_camera_calibration").val();
  var listOfMarkerlessComponents = [
    "polycam_data",
    "matcher",
    "number_of_localizations",
    "global_feature",
    "local_feature",
    "minimum_number_of_matches",
    "inlier_threshold",
  ];
  var listofApriltagComponents = ["apriltag_size"];

  switch (calibrationType) {
    case "AprilTag":
      addSavedCalibrationFields();
      listOfMarkerlessComponents.map(removeFormElementsForUI);
      break;
    case "Manual":
      addSavedCalibrationFields();
      listOfMarkerlessComponents.map(removeFormElementsForUI);
      listofApriltagComponents.map(removeFormElementsForUI);
      break;
    case "Markerless":
      addSavedCalibrationFields();
      listofApriltagComponents.map(removeFormElementsForUI);
      break;
  }

  return;
}

// Function to save roi and tripwires
function saveRois(roi_values) {
  $("#roi-form").submit();
}

if (svgCanvas) {
  // Clicking empty canvas deselects the region being edited and drops merge picks
  svgCanvas.click(function (evt) {
    if (adding || dragging || wasDragging) return;
    // Clicks on tripwires keep a pending tripwire merge pick; anything else drops it
    if (!tripwireMergePick || !isTripwireElement(evt.target))
      clearMergeSelection();
    if (!activeEditGroup) return;
    exitEditMode(activeEditGroup);
    stringifyRois();
  });

  // Drag out the selection-area rectangle while a "Select Area" tool is active
  svgCanvas.mousedown(function (e) {
    roiAreaSelect.mouseDown(svgCanvas, e);
    tripwireAreaSelect.mouseDown(svgCanvas, e);
  });

  svgCanvas.mousemove(function (e) {
    roiAreaSelect.mouseMove(e);
    tripwireAreaSelect.mouseMove(e);
  });

  svgCanvas.mouseup(function (e) {
    if (
      roiAreaSelect.mouseUp(e, DRAG_SLOP_PX) ||
      tripwireAreaSelect.mouseUp(e, DRAG_SLOP_PX)
    ) {
      return;
    }

    if (dragging || !adding) return;
    drawing = true;

    var offset = $("#svgout").offset();
    var thisPoint = [
      parseInt(e.pageX - offset.left),
      parseInt(e.pageY - offset.top),
    ];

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
        while (document.getElementById("tripwire_" + tripwireIndex) !== null) {
          tripwireIndex++;
        }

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

    for (var pt = 0; pt < roi_points.length; pt += 2) {
      g.circle(roi_points[pt], roi_points[pt + 1], radius).addClass("vertex");
    }

    var poly = g.polygon(roi_points);
    poly.addClass("poly");

    // Reorder so the polygon is on the bottom
    poly.prependTo(poly.node.parentElement);

    bindPolygonClickHandler(g, poly);

    // Set ROI before (and below) sensor circle if on sensor page
    if ($(".sensor").length) {
      g.insertBefore(svgCanvas.selectAll(".sensor")[0]);
    }

    // Hide ROI if on the calibration page and it isn't selected
    if ($("#calibrate").length && !$("#id_area_2").is(":checked")) {
      $(".roi").hide();
    }

    if (type == "roi") {
      $("#roi-template")
        .clone(true)
        .attr({
          id: "form-" + i,
          for: i,
        })
        .appendTo("#roi-fields")
        .find("input.roi-title")
        .val(e.title)
        .attr({
          id: "input-" + i,
          "aria-labelledby": "label-" + i,
        })
        .closest(".input-group")
        .find("label")
        .attr({
          id: "label-" + i,
          for: "input-" + i,
        });

      $("#form-" + i)
        .find(".roi-topic > label")
        .text("Topic:  ");
      $("#form-" + i)
        .find(".roi-topic > .topic-text")
        .text(APP_NAME + "/event/region/" + scene_id + "/" + index + "/count");

      // Set volumetric checkbox and related fields
      if (e.volumetric !== undefined) {
        $("#form-" + i)
          .find(".roi-volumetric")
          .prop("checked", e.volumetric);
      }

      // Set height field
      if (e.height !== undefined) {
        $("#form-" + i)
          .find(".roi-height")
          .val(e.height);
      }

      // Set buffer size field
      if (e.buffer_size !== undefined) {
        $("#form-" + i)
          .find(".roi-buffer")
          .val(e.buffer_size);
      }

      // Set ROI type field
      if (e.type !== undefined) {
        $("#form-" + i)
          .find(".roi-type")
          .val(e.type);
      }

      for (var sector in e.sectors.thresholds) {
        var color = e.sectors.thresholds[sector].color;
        var min = e.sectors.thresholds[sector].color_min;
        $("#form-" + i)
          .find("input." + color + "_min")
          .val(min);
      }
      $("#form-" + i)
        .find("input." + "range_max")
        .val(e.sectors.range_max);

      document.querySelectorAll(".topic-text").forEach((element) => {
        element.addEventListener("click", () => {
          const text = element.textContent;
          if (navigator.clipboard !== undefined) {
            navigator.clipboard.writeText(text);
          }
        });
      });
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

function drawSensor(sensor, index, type) {
  var i = type + "_" + index;

  if (type === "child_sensor" && document.getElementById(i)) {
    var name_text = document.getElementById(i).querySelector("#name");
    var hierarchy_text = document.getElementById(i).querySelector("#hierarchy");
    if (Number.isFinite(sensor.x) && Number.isFinite(sensor.y)) {
      var p = metersToPixels([sensor.x, sensor.y], scale, scene_y_max);
      sensor.x = p[0];
      sensor.y = p[1];
      var sensor_circle = document.querySelector("#" + i + " > .sensor");
      sensor_circle.setAttribute("cx", sensor?.x);
      sensor_circle.setAttribute("cy", sensor?.y);
      name_text.setAttribute("x", sensor?.x);
      name_text.setAttribute("y", sensor?.y - 7);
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
        document.getElementById(i).appendChild(replacement);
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
      sensor.points.forEach(function (m) {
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

      sensor.points.forEach(function (p) {
        p = metersToPixels(p, scale, scene_y_max);
        tempPoints.push(p[0], p[1]);
      });

      var center = polyCenter(tempPoints);
      var poly = g.polygon(tempPoints).addClass("area");
      var text = g.text(center[0], center[1], "").addClass("value");
    }

    if ($(".sensor-icon", this).length) {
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

    var nameText = g
      .text(sensor.x, sensor.y - 7, sensor.title)
      .attr({ id: "name" });
    var hierarchyText = g
      .text(sensor.x, sensor.y + 15, sensor.from_child_scene)
      .attr({ id: "hierarchy" });
  }
}

function setColorForAllROIs() {
  const all_rois = getRoiValues("form-control roi-title", "roi");
  for (var roi of all_rois) {
    roi = roi.split("_")[1];
    setROIColor(roi, 0);
  }
}

// Toggle ROI/tripwire name label visibility (independent of whether the toggle UI exists on this page)
function setRoiNameVisibility(enabled) {
  $("#svgout").toggleClass("show-roi-names", enabled);
}

function setROIColor(roi_id, occupancy) {
  var roi_polygon = document.querySelector("#roi_" + roi_id + " polygon");
  if (roi_polygon) {
    if (is_coloring_enabled) {
      var color = getColorForValue(roi_id, occupancy, roi_color_sectors);
      roi_polygon.style.fill = color;
    } else {
      var typeInput = document.querySelector(
        '.form-roi[for="roi_' + roi_id + '"] .roi-type',
      );
      roi_polygon.style.fill = typeInput
        ? roiGroupColorForKey(typeInput.value.trim())
        : "white";
    }
  }
}

function setSensorColor(sensor_id, value, area) {
  const sensor_area =
    area === "circle"
      ? document.querySelector(`#sensor_${sensor_id} circle`)
      : area === "poly"
        ? document.querySelector(`#sensor_${sensor_id} polygon`)
        : null;
  if (sensor_area) {
    if (is_coloring_enabled) {
      var color = getColorForValue(sensor_id, value, singleton_color_sectors);
      sensor_area.style.fill = color;
    } else {
      sensor_area.style.fill = "white";
    }
  }
}

function setupSceneRotationTranslationFields(event = null) {
  var map_file_name;
  if (event) {
    map_file_name = event.target.files[0].name;
  } else {
    var map_file_url = document.querySelector("#map_wrapper a");
    if (map_file_url) {
      map_file_name = map_file_url.getAttribute("href").split("/").pop();
    } else {
      map_file_name = "";
    }
  }
  var uploaded_file_ext = map_file_name.split(".").pop();
  if (uploaded_file_ext == "glb" || uploaded_file_ext == "zip") {
    scene_rotation_translation_config = false;
  } else {
    scene_rotation_translation_config = true;
  }

  var rotation_translation_elements = [
    "rotation_x_wrapper",
    "rotation_y_wrapper",
    "rotation_z_wrapper",
    "translation_x_wrapper",
    "translation_y_wrapper",
    "translation_z_wrapper",
  ];
  updateElements(
    rotation_translation_elements,
    "hidden",
    scene_rotation_translation_config,
  );
}

function setupGenerateMesh() {
  const generateMeshButton = document.getElementById("generate_mesh");
  const saveButton = document.getElementById("save");
  const mapInput = document.getElementById("id_map");

  saveButton?.addEventListener("click", async (e) => {
    const allowedExtensions = ["mp4", "mov", "avi", "webm", "mkv"];

    const file = mapInput?.files?.[0];
    if (!file) {
      // No file selected; nothing to validate here.
      return;
    }
    const extension = file.name.split(".").pop().toLowerCase();

    const isVideoMime = file.type.startsWith("video/");
    const isVideoExt = allowedExtensions.includes(extension);

    if (isVideoMime && isVideoExt) {
      e.preventDefault();
      alert("Please click generate mesh when uploading video file.");
      return;
    }
  });

  if (!generateMeshButton) return;

  // Start monitoring mapping service status
  startMappingServiceStatusMonitoring();

  generateMeshButton?.addEventListener("click", async (e) => {
    e.preventDefault();

    const sceneId = document.getElementById("sceneUID")?.value;
    const form = document.getElementById("scene_update_form");

    if (!sceneId) return alert("Scene ID not found");
    if (!form) return alert("Form not found");

    // Show loading state
    const spinner = document.getElementById("mesh_spinner");

    spinner?.classList.remove("d-none");
    generateMeshButton.dataset.meshRunning = "1";
    generateMeshButton.disabled = true;

    try {
      const startResult = await generateMeshFromCameras(sceneId, form);
      if (!startResult) return;

      const requestId = startResult.request_id;
      if (!requestId) {
        throw new Error("Backend did not return request_id");
      }

      const statusResult = await pollMeshStatus(sceneId, requestId);

      alert("Mesh generated successfully! The scene map has been updated.");

      $("#id_rotation_x").val(0);
      $("#id_rotation_y").val(0);
      $("#id_rotation_z").val(0);
      $("#id_translation_x").val(0);
      $("#id_translation_y").val(0);
      $("#id_translation_z").val(0);
      window.location.reload();
    } catch (err) {
      console.error(err);
      alert("Mesh generation failed: " + (err?.message ?? String(err)));
    } finally {
      // Hide loading state
      spinner?.classList.add("d-none");
      generateMeshButton.dataset.meshRunning = "0";
      generateMeshButton.disabled = false;
    }
  });
}

async function pollMeshStatus(sceneId, requestId) {
  const timeout = 15 * 60 * 1000; // 15 minutes
  const start = Date.now();

  while (true) {
    if (Date.now() - start > timeout) {
      throw new Error("Timed out waiting for mesh generation.");
    }

    const data = await requestJson(
      `/scene/generate-mesh-status/${sceneId}/?request_id=${encodeURIComponent(requestId)}`,
      { csrfToken: null, errorMessage: () => "Status check failed" },
    );

    if (data.success === false) {
      throw new Error(data?.error || "Mesh generation failed");
    }

    if (data.state === "complete") {
      return data;
    }

    if (data.state === "failed") {
      throw new Error(data.error || "Mesh generation failed");
    }

    // Wait before next poll
    await new Promise((r) => setTimeout(r, 1500));
  }
}

async function generateMeshFromCameras(sceneId, form, overrideGlb = false) {
  const url = `/scene/generate-mesh/${sceneId}/`;

  const formData = new FormData(form);
  if (overrideGlb) formData.append("override_glb", "true");

  // Make sure CSRF is sent (Django)
  const csrfToken = getCsrfToken() || getCookie("csrftoken");

  let data;
  try {
    data = await requestJson(url, {
      method: "POST",
      csrfToken,
      headers: { Accept: "application/json" },
      body: formData,
      errorMessage: (status) => `Generate mesh failed (HTTP ${status})`,
    });
  } catch (error) {
    if (error.status === 409 && error.data?.glb_applied && !overrideGlb) {
      const confirmed = confirm(
        "A GLB map is applied to this scene. Generating a mesh replaces it " +
          "with the generated mesh. The uploaded GLB stays stored and can be " +
          "applied again later. Continue?",
      );
      if (!confirmed) return null;
      return generateMeshFromCameras(sceneId, form, true);
    }
    throw error;
  }

  if (data.success === false) {
    throw new Error(data.error || "Generate mesh failed");
  }

  // expects { success: true, request_id: "..." }
  if (!data.request_id) {
    throw new Error("Generate mesh response missing request_id");
  }

  return data;
}

// Optional cookie helper if you don't already have one:
function getCookie(name) {
  const match = document.cookie.match(new RegExp("(^| )" + name + "=([^;]+)"));
  return match ? decodeURIComponent(match[2]) : null;
}

async function checkMappingServiceStatus() {
  const generateMeshButton = document.getElementById("generate_mesh");
  if (!generateMeshButton) return;

  const tokenElement = document.getElementById("auth-token");
  if (!tokenElement) {
    console.warn(
      "Authentication token not found for mapping service status check",
    );
    return;
  }

  const authToken = `Token ${tokenElement.value}`;

  try {
    const response = await fetch("/mapping-service/status/", {
      method: "GET",
      headers: {
        "Content-Type": "application/json",
        Authorization: authToken,
      },
    });

    if (response.ok) {
      const status = await response.json();

      if (status.available) {
        // Service is available, show the button
        generateMeshButton.style.display = "inline-block";
        const running = generateMeshButton.dataset.meshRunning === "1";
        if (!running) {
          generateMeshButton.disabled = false;
        }
        generateMeshButton.title =
          "Generate 3D mesh from camera images using mapping service";

        console.log("Mapping service is available:", status);
      } else {
        // Service is not available, hide the button
        generateMeshButton.style.display = "none";
        console.warn("Mapping service is not available:", status.error);
      }
    } else {
      // Error response, hide the button
      generateMeshButton.style.display = "none";
      console.error("Failed to check mapping service status:", response.status);
    }
  } catch (error) {
    // Network error or other issue, hide the button
    generateMeshButton.style.display = "none";
    console.error("Error checking mapping service status:", error);
  }
}

// Set up periodic status check
function startMappingServiceStatusMonitoring() {
  // Check immediately
  checkMappingServiceStatus();

  // Then check every 30 seconds
  setInterval(checkMappingServiceStatus, 30000);
}

$(document).ready(function () {
  const exportScene = document.getElementById("export-scene");
  const importButton = document.getElementById("scene-import");
  const tokenElement = document.getElementById("auth-token");

  if (importButton) {
    importButton.onclick = async function (e) {
      e.preventDefault();

      const inputElement = e.target;
      const authToken = `Token ${tokenElement.value}`;
      const restclient = new RESTClient(REST_URL, authToken);
      const importSpinner = document.getElementById("import-spinner");
      const zipFileInput = document.getElementById("id_zipFile");
      const errorList = document.getElementById("global-error-list");
      const errorContainer = document.getElementById("top-error-list");
      const warningList = document.getElementById("global-warning-list");
      const warningContainer = document.getElementById("top-warning-list");

      const showError = (messages) => {
        errorList.innerHTML = "";
        warningContainer.style.display = "none";

        for (const key in messages) {
          if (Array.isArray(messages[key])) {
            messages[key].forEach((msg) => {
              errorList.insertAdjacentHTML("beforeend", `<li>${msg}</li>`);
            });
          } else {
            errorList.insertAdjacentHTML(
              "beforeend",
              `<li>${messages[key]}</li>`,
            );
          }
          errorContainer.style.display = "block";
        }
      };

      const showWarnings = async (warnings, restClient) => {
        warningList.innerHTML = "";
        for (const key in warnings) {
          if (Array.isArray(warnings[key])) {
            for (const msg of warnings[key]) {
              let messageText = "";
              let message = msg[0];

              if (message && typeof message === "object") {
                const fields = ["name", "sensor_id", "error"];
                const field =
                  fields.find((f) => message[f]) ||
                  Object.keys(message).find((f) => message[f]);
                if (field) {
                  const value = message[field];
                  messageText = String(Array.isArray(value) ? value[0] : value);
                  if (field !== "name" && field !== "sensor_id") {
                    const label = msg[1]?.name ? `${msg[1].name}: ` : "";
                    const text = document.createElement("span");
                    text.textContent = label + messageText;
                    messageText = text.innerHTML;
                  }
                }
              }
              if (
                messageText.includes("orphaned camera") ||
                messageText.includes(
                  "sensor with this Sensor ID already exists",
                )
              ) {
                const isCamera = key === "cameras";
                const userConfirmed = confirm(
                  `Do you want to orphan "${msg[1].name}" to the imported scene?`,
                );
                if (userConfirmed) {
                  try {
                    let updateResponse;
                    if (isCamera) {
                      // Send the exported camera (minus its sensor_id) so the
                      // calibration is applied along with the scene link.
                      const { sensor_id: _ignored, ...cameraData } = msg[1];
                      updateResponse = await restClient.updateCamera(
                        msg[1].sensor_id,
                        cameraData,
                      );
                    } else {
                      let sensorData = {
                        scene: msg[1].scene,
                        center: msg[1].center,
                      };
                      if (msg[1].area === "circle") {
                        sensorData.radius = msg[1].radius;
                        sensorData.area = msg[1].area;
                      }
                      if (msg[1].area === "poly" || msg[1].area === "scene") {
                        sensorData.points = msg[1].points;
                        sensorData.area = msg[1].area;
                      }
                      updateResponse = await restClient.updateSensor(
                        msg[1].name,
                        sensorData,
                      );
                    }
                    console.log("Update successful:", updateResponse);
                  } catch (err) {
                    warningList.insertAdjacentHTML(
                      "beforeend",
                      `<li>Failed to orphan: ${messageText}</li>`,
                    );
                  }
                } else {
                  warningList.insertAdjacentHTML(
                    "beforeend",
                    `<li>${messageText}</li>`,
                  );
                  warningContainer.style.display = "block";
                }
              } else {
                warningList.insertAdjacentHTML(
                  "beforeend",
                  `<li>${messageText}</li>`,
                );
                warningContainer.style.display = "block";
              }
            }
          }
        }
      };

      if (!zipFileInput.files.length) {
        showError("ZipFile field cannot be empty");
        return;
      }

      try {
        importSpinner.style.display = "block";

        // Directly upload the ZIP to import-scene endpoint
        const response = await fetch("/api/v1/import-scene/", {
          method: "POST",
          headers: { Authorization: authToken },
          body: new FormData(inputElement.form),
        });

        importSpinner.style.display = "none";
        let result;
        try {
          result = await response.json();
        } catch {
          showError({
            error: [`Import failed (${response.status})`],
          });
          return;
        }

        if (!response.ok) {
          if (result.scene) {
            showError(result.scene);
            return;
          }
          if (
            result.cameras ||
            result.calibration_markers ||
            result.tripwires ||
            result.regions ||
            result.sensors
          ) {
            await showWarnings(result, restclient);
            return;
          }
          const message = result.error || `Import failed (${response.status})`;
          showError(
            typeof message === "string" ? { error: [message] } : message,
          );
          return;
        }

        if (result.scene) {
          showError(result.scene);
          return;
        }

        if (
          result.cameras ||
          result.calibration_markers ||
          result.tripwires ||
          result.regions ||
          result.sensors
        ) {
          await showWarnings(result, restclient);
          await new Promise((resolve) => setTimeout(resolve, 2000));
        }

        // Redirect or refresh after successful import
        window.location.href = window.location.origin;
      } catch (error) {
        importSpinner.style.display = "none";
        showError(error);
      }
    };
  }

  if (exportScene) {
    exportScene.onclick = async function () {
      const authToken = `Token ${tokenElement.value}`;
      const restclient = new RESTClient(REST_URL, authToken);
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
    };
  }
  if ($("#scale").val() !== "") {
    scale = $("#scale").val();
  }
  if ($("#map-origin").val()) {
    setMapOrigin($("#map-origin").val().split(",").map(parseFloat));
  }

  is_coloring_enabled = localStorage.getItem("visualize_rois") === "true";
  setRoiNameVisibility(is_coloring_enabled);

  const coloring_toggle = $("input#coloring-switch");
  if (coloring_toggle.length) {
    coloring_toggle.prop("checked", is_coloring_enabled);
    setColorForAllROIs();
  }

  coloring_toggle.on("change", function () {
    const isChecked = $(this).is(":checked");
    is_coloring_enabled = isChecked;
    localStorage.setItem("visualize_rois", isChecked);
    setRoiNameVisibility(isChecked);
    setColorForAllROIs();
  });

  // Operations to take after images are loaded
  $(".content").imagesLoaded(function () {
    // Camera calibration interface
    if (window.location.href.includes("/cam/calibrate/")) {
      initializeCalibrationSettings();
    }

    // SVG scene implementation
    if (svgCanvas) {
      var $image = $("#map img");
      var image_w = $image.width();
      var $rois = $("#id_rois");
      var $tripwires = $("#tripwires");
      var $child_rois = $("#id_child_rois");
      var $child_tripwires = $("#child_tripwires");
      var $child_sensors = $("#child_sensors");

      var image_src = $image.attr("src");

      // Save image height as global for use in plotting
      scene_y_max = $image.height();
      $image.remove();

      $("#svgout").width(image_w).height(scene_y_max);
      var image = svgCanvas.image(image_src, 0, 0, image_w, scene_y_max);

      $("#svgout").show();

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

        var sensor_px = metersToPixels(
          [sensor_x, sensor_y],
          scale,
          scene_y_max,
        );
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

      $(".singleton").each(function () {
        var sensor = $.parseJSON($(".area-json", this).val());
        var i = $(".sensor-id", this).text();
        var g = svgCanvas.group();
        drawSensor(sensor, i, "sensor");
        if (sensor.sectors.thresholds.length > 0) {
          singleton_color_sectors[i] = sensor.sectors;
        }
      });

      // ROI Management //
      if ($rois.val()) {
        rois = [];
        tripwires = [];

        rois = JSON.parse($rois.val());
        rois.forEach(function (e, index) {
          drawRoi(e, e.uuid, "roi");

          if (e.sectors.thresholds.length > 0) {
            roi_color_sectors[e.uuid] = e.sectors;
          }
        });

        if ($tripwires.length) {
          tripwires = JSON.parse($tripwires.val());

          // Convert meters to pixels for displaying the tripwire
          tripwires.forEach((t) => {
            t.points[0] = metersToPixels(t.points[0], scale, scene_y_max);
            t.points[1] = metersToPixels(t.points[1], scale, scene_y_max);
          });

          tripwires.forEach(function (e, index) {
            newTripwire(e, e.uuid, "tripwire");
          });
          numberTripwires();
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

        if (!$("#map").hasClass("singletonCal")) {
          numberRois();
          numberTripwires();
        }

        // Save ROI's
        $("#save-rois, #save-trips").on("click", function (event) {
          var tripwire_values = getRoiValues(
            "form-control tripwire-title",
            "tripwire",
          );
          var rois_values = getRoiValues("form-control roi-title", "roi");
          rois_values = rois_values.concat(tripwire_values);
          if (event.target.id == "save-trips") {
            saveRois(rois_values);
          } else if (event.target.id == "save-rois") {
            saveRois(rois_values);
          }
        });
      }

      $("#new-roi").on("click", function () {
        // A finished selection box becomes a ready-made rectangular ROI instead
        // of starting the click-by-click polygon tool.
        if (roiAreaSelect.getBoundsPx()) {
          createRoiFromSelection();
        } else {
          addPoly();
        }
      });

      $("#new-tripwire").on("click", function () {
        addTripwire();
      });

      $("#select-roi-area").on("click", function () {
        startSelectArea();
      });

      $("#select-tripwire-area").on("click", function () {
        startTripwireSelectArea();
      });

      // Single-item removal via the trash icon is a direct, final action (unlike
      // the staged region-selection/merge/auto-ROI tooling, which uses
      // handleRegionDelete() for local-only edits pending an explicit Save).
      // Persist it immediately, as with the rest of the manual ROI/tripwire flow.
      $(".roi-remove").on("click", function () {
        var $group = $(this).closest(".form-roi");
        var r = confirm("Are you sure you wish to remove this ROI?");

        if (r == true) {
          $("#" + $group.attr("for")).remove();
          $group.remove();
          numberRois();
          saveRois(getRoiValues("form-control roi-title", "roi"));
        }
      });

      $(".tripwire-remove").on("click", function () {
        var $group = $(this).closest(".form-tripwire");
        var r = confirm("Are you sure you wish to remove this tripwire?");

        if (r == true) {
          deleteTripwire($group.attr("for"));
        }
      });
    }

    setColorForAllROIs();
  });

  // MQTT management (see https://github.com/mqttjs/MQTT.js)
  if ($("#broker").length != 0) {
    // Set broker value to the hostname of the current page
    // since broker runs on web server by default
    var host = window.location.hostname;
    var port = window.location.port;
    var broker = $("#broker").val();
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

    $("#broker-address").text(host);
    checkBrokerConnections()
      .then(() => {
        console.log("Broker connections checked");
      })
      .catch((error) => {
        console.log("An error occurred:", error);
      });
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

  $("#roi-form").submit(function (event) {
    stringifyRois();
    stringifyTripwires();
  });

  $("#fullscreen").on("click", function () {
    if (fullscreen) {
      $(".scene-map, .wrapper").addClass("container-fluid");
      $("#svgout").removeClass("fullscreen");
      $("body").css({
        "padding-top": "5rem",
        "padding-bottom": "5rem",
      });
      $(".hide-fullscreen").show();
      $(this).val("^");
      fullscreen = false;
    } else {
      $(".scene-map, .wrapper").removeClass("container-fluid");
      $("body").css({
        "padding-top": "0",
        "padding-bottom": "0",
      });
      $("#svgout").addClass("fullscreen");
      $(".hide-fullscreen").hide();
      $(this).val("v");
      fullscreen = true;
    }
  });

  $("input#show-trails").on("change", function () {
    if ($(this).is(":checked")) show_trails = true;
    else show_trails = false;
  });

  $("input#show-telemetry").on("change", function () {
    if ($(this).is(":checked")) show_telemetry = true;
    else show_telemetry = false;
  });

  $("input#show-association-windows").on("change", function () {
    show_association_windows = $(this).is(":checked");
  });

  $(".form-group")
    .find("input[type=text], input[type=number], select")
    .addClass("form-control");

  $(".form-group").each(function () {
    var label = $(this).find("label").first().attr("id");

    $("input", this).attr("aria-labelledby", label);
  });

  setupChildScene();

  if (
    document.getElementById("assetCreateForm") ||
    document.getElementById("assetUpdateForm")
  ) {
    if (document.getElementById("assetCreateForm"))
      $("#assetCreateForm").ready(toggleAsset3D);
    if (document.getElementById("assetUpdateForm"))
      $("#assetUpdateForm").ready(toggleAsset3D);
    $("#id_model_3d").on("change", toggleAsset3D);
  }

  if (document.getElementById("updateSceneForm")) {
    $("#updateSceneForm").ready(setupCalibrationType);
    $("#id_camera_calibration").on("change", setupCalibrationType);

    setupSceneRotationTranslationFields();
    $("#id_map").on("change", (e) => {
      setupSceneRotationTranslationFields(e);
    });

    // Setup Generate Mesh button
    setupGenerateMesh();
  }

  if (document.getElementById("createSceneForm")) {
    document.getElementById("id_scale").required = true;
    $("#id_map").on("change", (e) => {
      var uploaded_file_name = e.target.files[0].name;
      var uploaded_file_ext = uploaded_file_name.split(".").pop();
      if (uploaded_file_ext == "glb" || uploaded_file_ext == "zip") {
        document.getElementById("scale_wrapper").hidden = true;
        document.getElementById("id_scale").required = false;
      } else {
        document.getElementById("scale_wrapper").hidden = false;
        document.getElementById("id_scale").required = true;
      }
    });
  }

  $("#calibrate form").submit(function (event) {
    stringifySingletonColorRange();

    /* Checks that polygon is closed before submitting. */
    var poly_checked = $("#id_area_2").is(":checked");
    var poly_val = $("#id_rois").val();
    var poly_error_message =
      "Polygon area is not properly configured. Make sure it has at least 3 vertices.";

    if (poly_checked) {
      if (adding) {
        alert("Please close the polygon area prior to saving.");
        return false;
      }
      try {
        var poly_parsed = JSON.parse(poly_val);
        if (poly_parsed[0].points.length > 2) {
          return true; // Go ahead and submit the form
        } else {
          alert(poly_error_message);
          $("#redraw").click();
          return false;
        }
      } catch (error) {
        alert(poly_error_message);
        return false;
      }
    }
    return true; // Normally submit the form
  });
});

// Export functions for ES module consumers (e.g., scene-update-osm-roi.js)
export {
  drawRoi,
  numberRois,
  stringifyRois,
  editPolygon,
  getSelectionBoundsMeters,
  clearSelectionArea,
  getTripwireSelectionBoundsMeters,
  clearTripwireSelectionArea,
  drawOsmTripwire,
};
