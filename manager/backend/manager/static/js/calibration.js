// SPDX-FileCopyrightText: (C) 2023 - 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

"use strict";

import { APP_NAME, IMAGE_CALIBRATE } from "/static/js/constants.js";

var calibration_strategy;
let camera_calibration;
/** @type {Promise<object> | null} */
let cameraCalibrationPromise = null;
const AUTOCALIB_PROXY_BASE = "/api/v1/autocalibration";

function isLegacyCalibratePage() {
  return window.location.href.includes("/cam/calibrate/");
}

/**
 * Lazy-load cameracalibrate.js (and /static/assets/three.module.js).
 * That asset is the same Three revision as the Vite UI (see
 * manager/Makefile THREEJS_VERSION). Still lazy so scene detail does not
 * evaluate two module URLs and trip the dual-instance warning.
 */
function ensureCameraCalibration() {
  if (camera_calibration) {
    return Promise.resolve(camera_calibration);
  }
  if (!cameraCalibrationPromise) {
    cameraCalibrationPromise = import("/static/js/cameracalibrate.js").then(
      ({ ConvergedCameraCalibration }) => {
        camera_calibration = new ConvergedCameraCalibration();
        window.camera_calibration = camera_calibration;
        return camera_calibration;
      },
    );
  }
  return cameraCalibrationPromise;
}

// Only instantiate the legacy Three viewport on the calibrate page.
document.addEventListener("DOMContentLoaded", function () {
  if (isLegacyCalibratePage()) {
    void ensureCameraCalibration();
  }
});

async function startCameraCalibration(cameraUID, image, intrinsics) {
  try {
    const response = await fetch(
      `${AUTOCALIB_PROXY_BASE}/cameras/${cameraUID}/calibration`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          image: image,
          intrinsics: intrinsics,
        }),
      },
    );

    if (!response.ok) {
      throw new Error(`HTTP ${response.status} - ${response.statusText}`);
    }

    const data = await response.json();
    console.log(`Calibration started for ${cameraUID}:`, data);
    return data;
  } catch (error) {
    console.error(`Error starting calibration for ${cameraUID}:`, error);
    return { status: "error", message: error.message };
  }
}

async function getCalibrationServiceStatus() {
  try {
    const response = await fetch(`${AUTOCALIB_PROXY_BASE}/status`, {
      method: "GET",
      headers: {
        "Content-Type": "application/json",
      },
    });

    if (!response.ok) {
      console.log(`HTTP status: ${response.status}`);
    }

    const data = await response.json();
    return data;
  } catch (error) {
    console.warn("Error:", error);
  }
}

async function registerScene(sceneId) {
  const url = `${AUTOCALIB_PROXY_BASE}/scenes/${sceneId}/registration`;

  try {
    const response = await fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({}),
    });

    if (!response.ok) {
      const errorData = await response.json();
      throw new Error(
        `Error ${response.status}: ${errorData.message || response.statusText}`,
      );
    }

    const data = await response.json();
    return data;
  } catch (error) {
    console.error("Failed to register scene:", error);
    throw error;
  }
}

async function getSceneRegistrationStatus(sceneId) {
  const response = await fetch(
    `${AUTOCALIB_PROXY_BASE}/scenes/${sceneId}/registration`,
    { cache: "no-store" },
  );
  if (!response.ok) {
    throw new Error(
      `Registration status unavailable (HTTP ${response.status})`,
    );
  }
  return response.json();
}

export async function registerSceneFor3DView(
  sceneId,
  sceneCameras,
  toast,
  mqttConnected = Promise.resolve(),
) {
  const toastId = "scene-registration-toast";
  const resultToastDelay = 10000;
  let progressStatus;
  try {
    const response = await getCalibrationServiceStatus();
    if (response?.status !== "running") return;

    let registration = await registerScene(sceneId);
    while (["registering", "busy"].includes(registration.status)) {
      const status = registration.status;
      if (status !== progressStatus) {
        const message =
          status === "registering"
            ? "Processing the scene data to enable auto calibration"
            : "Another scene is being registered. Waiting to register this scene.";
        if (progressStatus) {
          toast.updateToast(toastId, message);
        } else {
          toast.showToast(message, "default", toastId, null);
        }
        progressStatus = status;
      }

      await new Promise((resolve) => setTimeout(resolve, 2000));
      registration = await getSceneRegistrationStatus(sceneId);
      // Only a waiting scene is re-submitted; a re-POST while registering could repeat failed work.
      if (registration.status === "busy") {
        registration = await registerScene(sceneId);
      }
    }

    if (registration.status !== "success") {
      throw new Error(registration.message || "Scene registration failed");
    }
    if (progressStatus) {
      document.getElementById(toastId)?.remove();
      toast.showToast(
        "Dataset registered",
        "success",
        "None",
        resultToastDelay,
      );
    }
    // Calibration requests its frame over MQTT, so the button waits for the client.
    await mqttConnected;
    for (const [key, camera] of Object.entries(sceneCameras)) {
      if (key !== "undefined") camera.enableAutoCalibration(true);
    }
  } catch (error) {
    console.warn("Scene registration failed:", error);
    if (progressStatus) {
      document.getElementById(toastId)?.remove();
      toast.showToast(
        "Scene registration could not be completed",
        "danger",
        "None",
        resultToastDelay,
      );
    }
  }
}

function clearRegistrationRetry(btn) {
  if (btn) {
    delete btn.dataset.registrationRetry;
  }
}

function isPermanentRegistrationFailure(message) {
  // Missing maps and insufficient tags cannot be fixed by re-POSTing registration.
  return /cannot auto calibrate|no map available for scene/i.test(
    message || "",
  );
}

async function requestSceneRegistration(scene_id) {
  try {
    const response = await registerScene(scene_id);
    if (response) {
      await manageCalibrationState(response, scene_id);
    }
  } catch (error) {
    await manageCalibrationState(
      { status: "error", message: error.message },
      scene_id,
    );
  }
}

async function initializeCalibration(scene_id, socket) {
  socket.on("service_ready", (notification) => {
    console.log("Calibration service is ready:", notification);

    calibration_strategy = document.getElementById("calib_strategy").value;

    if (calibration_strategy === "Manual") {
      document.getElementById("auto-autocalibration").hidden = true;
    } else {
      if (notification.status === "running") {
        registerAutoCameraCalibration(scene_id, socket);
      }
    }
  });
}

async function registerAutoCameraCalibration(scene_id, socket) {
  const btn = document.getElementById("auto-autocalibration");
  if (btn) {
    clearRegistrationRetry(btn);
    btn.disabled = true;
    btn.title = "Initializing auto camera calibration";
    document.getElementById("calib-spinner").classList.remove("hide-spinner");
  }

  // Replace any prior handler so retries do not stack listeners.
  socket.off("register_result");
  socket.on("register_result", async (notification) => {
    if (notification.camera_calibration) {
      calibration_strategy = notification.camera_calibration;
      document.getElementById("calib_strategy").value = calibration_strategy;
    }
    await manageCalibrationState(notification.data, scene_id);
  });

  // The registration POST resolves synchronously with an error when the scene
  // map wasn't just updated, in which case no "register_result" socket event
  // is ever emitted, so the response must be handled here too.
  await requestSceneRegistration(scene_id);
}

async function manageCalibrationState(msg, scene_id) {
  const btn = document.getElementById("auto-autocalibration");
  if (btn) {
    if (msg.status == "registering") {
      document.getElementById("calib-spinner").classList.remove("hide-spinner");
      clearRegistrationRetry(btn);
      btn.disabled = true;
      btn.title = "Registering the scene";
    } else if (msg.status == "busy") {
      document.getElementById("calib-spinner").classList.remove("hide-spinner");
      clearRegistrationRetry(btn);
      btn.disabled = true;
      // REST sceneId is the requested scene; registeringSceneId is the one holding the worker.
      const busySceneId = msg?.registeringSceneId ?? msg?.scene_id;
      const busySceneName = msg?.registeringSceneName ?? msg?.scene_name;
      var button_message =
        busySceneId == scene_id
          ? "Scene updated, Registering the scene"
          : busySceneName
            ? "Unavailable, registering scene : " + busySceneName
            : "Unavailable, another scene is registering";
      btn.title = button_message;
    } else if (msg.status == "success") {
      document.getElementById("calib-spinner").classList.add("hide-spinner");
      clearRegistrationRetry(btn);
      if (calibration_strategy == "Markerless") {
        btn.title = "Go to 3D view for Markerless auto camera calibration.";
      } else {
        btn.disabled = false;
        btn.title = "Click to calibrate the camera automatically";
      }
    } else if (msg.status == "re-register") {
      await requestSceneRegistration(scene_id);
    } else if (msg.status == "error") {
      document.getElementById("calib-spinner").classList.add("hide-spinner");
      const message = msg.message || "Auto camera calibration failed";
      if (isPermanentRegistrationFailure(message)) {
        clearRegistrationRetry(btn);
        btn.disabled = true;
        btn.title = message;
      } else {
        // Retryable registration failure: click re-runs registerScene first.
        btn.dataset.registrationRetry = "1";
        btn.disabled = false;
        btn.title = `${message}. Click to retry registration`;
      }
    } else {
      document.getElementById("calib-spinner").classList.add("hide-spinner");
      clearRegistrationRetry(btn);
      btn.disabled = true;
      btn.title = msg.status;
    }
  }
}

function parseTransformList(raw) {
  if (raw == null) {
    return [];
  }
  const text = String(raw).trim();
  if (!text) {
    return [];
  }
  if (text.startsWith("[")) {
    try {
      const parsed = JSON.parse(text);
      if (Array.isArray(parsed)) {
        return parsed.map(String);
      }
    } catch (err) {
      /* fall through to CSV */
    }
  }
  return text.split(",");
}

async function initializeCalibrationSettings() {
  await ensureCameraCalibration();
  if ($(".cameraCal").length) {
    camera_calibration.initializeCamCanvas(
      $("#camera_img_canvas")[0],
      $("#camera_img").attr("src"),
    );
    camera_calibration.initializeViewport(
      $("#map_canvas_3D")[0],
      $("#scale").val(),
      $("#scene").val(),
      `Token ${$("#auth-token").val()}`,
    );

    const transformType = $("#id_transform_type").val();
    const initialTransforms = parseTransformList(
      $("#initial-id_transforms").val() || $("#id_transforms").val(),
    );
    const applyStoredPoints = () => {
      camera_calibration.initializeTransforms(initialTransforms, transformType);
    };
    const ready = camera_calibration.viewportReady;
    if (ready && typeof ready.then === "function") {
      ready.then(applyStoredPoints).catch((err) => {
        console.error("Viewport failed to load stored calibration points", err);
      });
    } else {
      applyStoredPoints();
    }

    // Set up callbacks for buttons in the calibration interface
    camera_calibration.setupResetPointsButton();
    camera_calibration.setupResetViewButton();
    camera_calibration.setupSaveCameraButton();
    camera_calibration.setupOpacitySlider();
    window.ssCollectCalibrationPose = () => camera_calibration.collectPose();
    camera_calibration.setupCalibrationParameterListeners();

    // Set all inputs with the id id_{{ field_name }} and distortion or intrinsic in the name to disabled
    $(
      "input[id^='id_'][name*='distortion'], input[id^='id_'][name*='intrinsic']",
    ).prop("disabled", true);

    // for all elements with the id enabled_{{ field_name }}
    // when the input is checked, disable the input with the id id_{{ field_name }}
    // otherwise, enable the input
    $("input[id^='enabled_']").on("change", function () {
      const field = $(this).attr("id").replace("enabled_", "");
      const input = $(`#id_${field}`);
      input.prop("disabled", $(this).is(":checked"));
    });
  }
}

async function updateCalibrationView(msg) {
  await ensureCameraCalibration();
  const image = "data:image/jpeg;base64," + msg.image;
  const cameraMatrix = [
    [$("#id_intrinsics_fx").val(), 0, $("#id_intrinsics_cx").val()],
    [0, $("#id_intrinsics_fy").val(), $("#id_intrinsics_cy").val()],
    [0, 0, 1],
  ];
  const distCoeffs = [
    $("#id_distortion_k1").val(),
    $("#id_distortion_k2").val(),
    $("#id_distortion_p1").val(),
    $("#id_distortion_p2").val(),
    $("#id_distortion_k3").val(),
  ];
  camera_calibration.updateCalibrationViews(
    image,
    cameraMatrix,
    distCoeffs,
    msg.resolution,
    msg.timestamp,
  );
  $("#snapshot").trigger("click");
}

async function updateCalibrationPTZPose(msg) {
  await ensureCameraCalibration();
  camera_calibration.updatePTZPose(
    msg,
    $("#scene").val(),
    $("#ptz_calibration_version").val(),
    $("#sensor_id").val(),
  );
}

async function handleAutoCalibrationPose(msg) {
  await ensureCameraCalibration();
  if (msg.status == "success") {
    camera_calibration.clearCalibrationPoints();
    camera_calibration.addAutoCalibrationPoints(msg);
    camera_calibration.calculateCalibrationIntrinsics();
  } else {
    alert(
      `${msg.message} Please try again.\n\nIf you keep getting this error, please check the documentation for known issues.`,
    );
  }

  document.getElementById("auto-autocalibration").disabled = false;
  document.getElementById("reset_points").disabled = false;
  document.getElementById("top_save").disabled = false;
}

async function setMqttForCalibration(client) {
  await ensureCameraCalibration();
  camera_calibration.setMqttClient(
    client,
    APP_NAME + IMAGE_CALIBRATE + $("#sensor_id").val(),
  );
}

export {
  initializeCalibration,
  registerAutoCameraCalibration,
  manageCalibrationState,
  initializeCalibrationSettings,
  updateCalibrationView,
  updateCalibrationPTZPose,
  handleAutoCalibrationPose,
  setMqttForCalibration,
  getCalibrationServiceStatus,
  startCameraCalibration,
  registerScene,
  getSceneRegistrationStatus,
  requestSceneRegistration,
};
