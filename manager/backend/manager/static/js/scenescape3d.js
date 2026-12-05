// SPDX-FileCopyrightText: (C) 2022 - 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

"use strict";

import * as THREE from "/static/assets/three.module.js";
import { OrbitControls } from "/static/examples/jsm/controls/OrbitControls.js";
import { GLTFLoader } from "/static/examples/jsm/loaders/GLTFLoader.js";
import { GUI } from "/static/examples/jsm/libs/lil-gui.module.min.js";
import Stats from "/static/examples/jsm/libs/stats.module.js";
import AssetManager from "/static/js/assetmanager.js";
import CameraManager from "/static/js/thing/managers/cameramanager.js";
import RegionManager from "/static/js/thing/managers/regionmanager.js";
import SensorManager from "/static/js/thing/managers/sensormanager.js";
import TripwireManager from "/static/js/thing/managers/tripwiremanager.js";
import { SetupInteractions } from "/static/js/interactions.js";
import Scene from "/static/js/thing/scene.js";
import { Draw } from "/static/js/draw.js";
import Toast from "/static/js/toast.js";
import { registerSceneFor3DView } from "/static/js/calibration.js";

import {
  initializeOpencv,
  resizeRendererToDisplaySize,
  checkMqttConnection,
} from "/static/js/utils.js";
import * as CONSTANTS from "/static/js/constants.js";
function main() {
  THREE.Object3D.DEFAULT_UP = new THREE.Vector3(0, 0, 1);
  let invisibleObject = new THREE.Object3D();

  //Camera related variables
  let cvLoaded = false;
  var opencvPromise = initializeOpencv();
  opencvPromise.then((result) => {
    cvLoaded = result;
  });

  const canvas = document.getElementById("scene");
  const sceneID = document.getElementById("scene-id").value;
  const isStaff = document.getElementById("is-staff");
  const isSuperuser = document.getElementById("is-superuser");
  const sceneName = document.getElementById("scene-name").value;
  const renderer = new THREE.WebGLRenderer({
    canvas: canvas,
    alpha: true,
    antialias: true,
    // Retain the drawing buffer when running under WebDriver (Selenium)
    preserveDrawingBuffer: navigator.webdriver === true,
  });
  renderer.toneMapping = THREE.ACESFilmicToneMapping; // Enable tone mapping
  renderer.toneMappingExposure = 1.0; // Default exposure for renderer
  const appName = "scenescape";
  let toast = Toast();

  // Set up scene cameras and set default camera
  const fov = 40;
  const aspect = canvas.width / canvas.height;
  const near = 0.1;
  const far = 2000;
  const perspectiveCamera = new THREE.PerspectiveCamera(fov, aspect, near, far);
  const orthographicCamera = new THREE.OrthographicCamera(
    0,
    1,
    1,
    0,
    near,
    far,
  );
  const drawObj = new Draw();

  const scene = new THREE.Scene();
  scene.add(invisibleObject);
  const axesHelper = new THREE.AxesHelper(10);
  scene.add(axesHelper);

  // Test-only scene-graph accessor for deterministic UI test assertions;
  // only rendered by the server when EXPOSE_TEST_HOOKS is set (test/CI stacks).
  if (document.getElementById("test-hooks-enabled")) {
    window.__testScene = scene;
  }

  // Camera variable to handle the current view
  let sceneViewCamera = perspectiveCamera;
  scene.add(sceneViewCamera);

  function setViewCamera(camera) {
    sceneViewCamera = camera;
  }

  const gltfLoader = new GLTFLoader();

  let showTrackedObjects = true;

  // Light intensity control constants
  const MIN_LIGHT_INTENSITY = 0.1;
  const MAX_LIGHT_INTENSITY = 3.0;
  let lightIntensity = 1.0; // Default light intensity

  //Setup control panel
  const panel = new GUI({ width: 310 });
  const panelSettings = {
    "show tracked objects": showTrackedObjects,
    "show platform frustums": true,
    "show association windows": false,
    "light intensity": lightIntensity,
  };
  panel.domElement.id = "panel-3d-controls";
  panel
    .add(panelSettings, "show tracked objects")
    .onChange(function (visibility) {
      showTrackedObjects = visibility;
      assetManager.setMarksVisibility(visibility);
    }).$widget.id = "tracked-objects-button";
  panel
    .add(panelSettings, "show platform frustums")
    .onChange(function (visibility) {
      if (assetManager) assetManager.setFrustumsVisible(visibility);
    }).$widget.id = "platform-frustums-button";

  panel
    .add(panelSettings, "show association windows")
    .onChange(function (visibility) {
      assetManager.setAssociationWindowsVisibility(visibility);
    }).$widget.id = "association-windows-button";

  // Add light intensity control
  panel
    .add(
      panelSettings,
      "light intensity",
      MIN_LIGHT_INTENSITY,
      MAX_LIGHT_INTENSITY,
      0.01,
    )
    .onChange(function (intensity) {
      lightIntensity = intensity;
      if (ambientLight) {
        ambientLight.intensity = intensity;
      }
      // Also adjust renderer exposure for more uniform effect on all surfaces
      renderer.toneMappingExposure = intensity;
    }).$widget.id = "light-intensity-slider";

  const orbitControls = new OrbitControls(
    perspectiveCamera,
    renderer.domElement,
  );
  const raycaster = new THREE.Raycaster();
  raycaster.params.Points.threshold = 0.01;
  const interactions = SetupInteractions(
    scene,
    renderer,
    raycaster,
    orbitControls,
    () => sceneViewCamera,
  );

  const camerasFolder = panel.addFolder("Camera Settings");
  const tripwiresFolder = panel.addFolder("Tripwires Settings");
  const regionsFolder = panel.addFolder("Regions Settings");
  const sensorsFolder = panel.addFolder("Sensors Settings");

  // Match Scene Settings: only Camera Settings starts expanded
  tripwiresFolder.close();
  regionsFolder.close();
  sensorsFolder.close();

  camerasFolder.setSelectedCamera = interactions.setSelectedCamera;
  camerasFolder.unsetSelectedCamera = interactions.unsetSelectedCamera;
  let cameraManager = null;

  let sceneThingManagers = {
    things: {
      camera: {
        manager: CameraManager,
        renderer: renderer,
        sceneViewCamera: sceneViewCamera,
        orbitControls: orbitControls,
        setViewCamera: setViewCamera,
        camerasFolder: camerasFolder,
      },
      tripwire: {
        manager: TripwireManager,
        tripwireFolder: tripwiresFolder,
        color: "#00ff00",
        height: 0.3,
      },
      region: {
        manager: RegionManager,
        regionsFolder: regionsFolder,
        color: "#ff0000",
        opacity: 0.4,
      },
      sensor: {
        manager: SensorManager,
        regionsFolder: sensorsFolder,
        color: "#0000ff",
        height: 0.3,
        opacity: 0.4,
      },
    },
  };

  const DEFAULT_CAMERA_OPACITY = 80;
  const DEFAULT_POINT_CLOUD_OPACITY = 85;
  const DEFAULT_POINT_CLOUD_SIZE = 0.12;
  const cameraPanelSettings = {
    "project all sensors": false,
    "all cameras opacity": DEFAULT_CAMERA_OPACITY,
    "all point clouds opacity": DEFAULT_POINT_CLOUD_OPACITY,
    "all point clouds size": DEFAULT_POINT_CLOUD_SIZE,
  };

  // Apply a value to one named control on every point cloud sensor.
  function setOnPointCloudSensors(controlName, value) {
    const cm = sceneThingManagers.things.camera.obj;
    if (!cm) return;
    for (const key in cm.sceneCameras) {
      const cam = cm.sceneCameras[key];
      if (key === "undefined" || !cam || !cam.isPointCloudSensor) continue;
      cam.executeOnControl(controlName, (control) => {
        if (control[0]) control[0].setValue(value);
      });
    }
  }

  const projectAllSensorsControl = camerasFolder
    .add(cameraPanelSettings, "project all sensors")
    .onChange(function (visibility) {
      const cm = sceneThingManagers.things.camera.obj;
      if (!cm) return;
      for (const key in cm.sceneCameras) {
        const cam = cm.sceneCameras[key];
        if (key === "undefined" || !cam) continue;
        const controlName = cam.isPointCloudSensor
          ? "project point cloud"
          : "project frame";
        cam.executeOnControl(controlName, (control) => {
          if (control[0]) control[0].setValue(visibility);
        });
      }
    });
  projectAllSensorsControl.$widget.id = "project-all-sensors";

  const allCamerasOpacityControl = camerasFolder
    .add(cameraPanelSettings, "all cameras opacity", 0, 100, 1)
    .onChange(function (weight) {
      const cm = sceneThingManagers.things.camera.obj;
      if (!cm) return;
      for (const key in cm.sceneCameras) {
        if (key !== "undefined" && cm.sceneCameras[key]) {
          if (cm.sceneCameras[key].isPointCloudSensor) continue;
          cm.sceneCameras[key].executeOnControl("opacity", (control) => {
            if (control[0]) control[0].setValue(weight);
          });
        }
      }
    });
  allCamerasOpacityControl.$input.id = "all-cameras-opacity";

  const allPointCloudsOpacityControl = camerasFolder
    .add(cameraPanelSettings, "all point clouds opacity", 0, 100, 1)
    .onChange((weight) =>
      setOnPointCloudSensors("point cloud opacity", weight),
    );
  allPointCloudsOpacityControl.$input.id = "all-point-clouds-opacity";

  const allPointCloudsSizeControl = camerasFolder
    .add(cameraPanelSettings, "all point clouds size", 0.01, 1.0, 0.01)
    .onChange((size) => setOnPointCloudSensors("point size", size));
  allPointCloudsSizeControl.$input.id = "all-point-clouds-size";

  function refreshGlobalCameraPanelControls() {
    const cm = sceneThingManagers.things.camera.obj;
    let hasCamera = false;
    let hasPointCloud = false;
    let hasSensor = false;
    if (cm) {
      for (const key in cm.sceneCameras) {
        const cam = cm.sceneCameras[key];
        if (key === "undefined" || !cam) continue;
        hasSensor = true;
        if (cam.isPointCloudSensor) hasPointCloud = true;
        else hasCamera = true;
      }
    }
    if (hasSensor) {
      projectAllSensorsControl.show();
    } else {
      projectAllSensorsControl.hide();
    }
    if (hasCamera) {
      allCamerasOpacityControl.show();
    } else {
      allCamerasOpacityControl.hide();
    }
    for (const control of [
      allPointCloudsOpacityControl,
      allPointCloudsSizeControl,
    ]) {
      if (hasPointCloud) {
        control.show();
      } else {
        control.hide();
      }
    }
  }

  refreshGlobalCameraPanelControls();

  // Ambient scene lighting
  const ambientColor = 0xa0a0a0; // Brighter ambient for more vibrant colors
  const ambientLight = new THREE.AmbientLight(ambientColor);
  scene.add(ambientLight);

  // Set initial intensity for light sensor control
  ambientLight.intensity = lightIntensity;

  const sceneBoundingBox = new THREE.Box3();

  let assetManager, client;
  let resolveMqttConnected;
  const mqttConnected = new Promise((resolve) => {
    resolveMqttConnected = resolve;
  });
  let isVARunning = false;
  async function loadThings() {
    let things = Object.keys(sceneThingManagers["things"]);
    await opencvPromise;
    sceneThingManagers.things.camera.sceneMesh = getMeshToProjectOn();
    for (const thing of things) {
      sceneThingManagers["things"][thing]["drawObj"] = drawObj;
      sceneThingManagers["things"][thing]["scene"] = scene;
      sceneThingManagers["things"][thing]["toast"] = toast;
      let thingManager = new sceneThingManagers["things"][thing]["manager"](
        sceneID,
      );
      thingManager.setPrivilege(isStaff);
      await thingManager.load(sceneThingManagers["things"][thing]);
      sceneThingManagers["things"][thing].obj = thingManager;
    }

    if (isStaff) {
      addSceneControls();
    }
    for (const thing of things) {
      if (thing !== "camera") {
        sceneThing.loadChildAnalytics(sceneThingManagers, thing);
      }
    }

    connectMQTT();
    autoCalibrationSetup(sceneThingManagers.things.camera.obj, mqttConnected);

    refreshGlobalCameraPanelControls();

    const checkboxes = panel.domElement.querySelectorAll(
      'input[type="checkbox"',
    );
    for (const checkbox of checkboxes) {
      checkbox.classList.add("lil-gui-toggle");
    }
  }

  const sceneThing = new Scene(
    sceneID,
    scene,
    panel,
    perspectiveCamera,
    orthographicCamera,
    renderer,
    toast,
    orbitControls,
    axesHelper,
    isStaff,
    isSuperuser,
  );
  sceneThing.loadMap(gltfLoader, loadThings, sceneBoundingBox);

  function addSceneControls() {
    const panelSettings = {
      "add camera": function () {
        toast.showToast("Please enter a camera name before saving the camera.");
        addCamera(undefined, "new-camera");
      },
    };

    const control = camerasFolder.add(panelSettings, "add camera");
  }

  function setViewCamera(camera) {
    sceneViewCamera = camera;
  }

  function addCamera(cameraUID, cameraName) {
    let newCamera = {
      uid: cameraUID,
      name: cameraName,
      isStoredInDB: false,
      translation: [0, 0, 0],
      rotation: [0, 0, 0],
    };
    let params = sceneThingManagers.things.camera;
    cameraManager = sceneThingManagers["things"]["camera"]["obj"];
    cameraManager.add(newCamera);

    if (cameraManager.sceneThings.hasOwnProperty(undefined)) {
      for (const camObj of cameraManager.sceneThings[undefined]) {
        if (camObj.name === cameraName) {
          camObj.addObject(params);
          if (client) {
            camObj.setMQTTClient(client, appName);
            camObj.setVARunning(isVARunning);
          }
          break;
        }
      }
    }

    const checkboxes = panel.domElement.querySelectorAll(
      'input[type="checkbox"',
    );
    for (const checkbox of checkboxes) {
      checkbox.classList.add("lil-gui-toggle");
    }
    refreshGlobalCameraPanelControls();
  }

  // MQTT Client
  async function connectMQTT() {
    // MQTT management (see https://github.com/mqttjs/MQTT.js)
    let brokerField = document.getElementById("broker");

    if (typeof brokerField != "undefined" && brokerField != null) {
      // Set broker value to the hostname of the current page
      // since broker runs on web server by default
      initializeMQTTBroker(brokerField);

      const urlSecure = "wss://" + window.location.host + "/mqtt";

      try {
        await checkMqttConnection(urlSecure);
      } catch (error) {
        console.error("MQTT port not available:", error);
        return;
      }

      console.log("Attempting to connect to " + $("#broker").val());
      client = mqtt.connect($("#broker").val());

      client.on("connect", () => {
        console.log("Connected to " + $("#broker").val());
        client.subscribe(appName + CONSTANTS.IMAGE_CAMERA + "+");
        console.log(
          "Subscribed to " + (appName + CONSTANTS.IMAGE_CAMERA + "+"),
        );
        client.subscribe(appName + CONSTANTS.POINTCLOUD_CAMERA + "+");
        console.log(
          "Subscribed to " + (appName + CONSTANTS.POINTCLOUD_CAMERA + "+"),
        );
        client.subscribe(appName + CONSTANTS.CMD_DATABASE);
        console.log("Subscribed to " + (appName + CONSTANTS.CMD_DATABASE));
        client.subscribe(appName + CONSTANTS.DATA_CAMERA + "+");
        console.log("Subscribed to " + (appName + CONSTANTS.DATA_CAMERA + "+"));

        // Subscribe to singleton sensor data - only for sensors in this scene
        const sensorManager = sceneThingManagers["things"]["sensor"]["obj"];
        if (sensorManager && sensorManager.sceneSensors) {
          for (const sensorId in sensorManager.sceneSensors) {
            if (sensorId !== "undefined") {
              const topic = appName + "/data/sensor/" + sensorId;
              client.subscribe(topic);
              console.log("Subscribed to sensor: " + topic);
            }
          }
        }

        if (sceneThing.isParent) {
          console.log(
            "Subscribed to " +
              (appName + CONSTANTS.EVENT + "/+" + "/" + sceneName + "/+/+"),
          );
          client.subscribe(
            appName + CONSTANTS.EVENT + "/+" + "/" + sceneName + "/+/+",
          );
        }
        cameraManager = sceneThingManagers["things"]["camera"]["obj"];
        for (const key in cameraManager.sceneCameras) {
          if (key !== "undefined") {
            cameraManager.sceneCameras[key].setMQTTClient(client, appName);
          }
        }
        resolveMqttConnected();
      });
    }

    client.on("message", (topic, data) => {
      handleMQTTMessage(topic, data);
    });

    client.on("error", (e) => {
      console.log("MQTT error: " + e);
    });
    assetManager = AssetManager(
      scene,
      subscribeToTracking,
      sceneViewCamera,
      renderer.domElement,
    );
    assetManager.loadAssets(gltfLoader);
    enableLiveView();
  }

  // Handle singleton sensor data (temperature, light, humidity, etc.)
  function handleSingletonSensorData(msg, topic) {
    try {
      // Extract sensor ID from topic: scenescape/data/sensor/{sensor_id}
      const sensorId = topic.split("/").pop();
      const subtype = msg.subtype || "unknown";
      const rawValue = msg.value;
      const value =
        typeof rawValue === "number" ? rawValue : parseFloat(rawValue);

      // Check if this is a light sensor for scene illumination control
      if (subtype === "light" || sensorId.toLowerCase().includes("_light")) {
        if (!Number.isFinite(value)) {
          console.warn(
            `Light sensor (${sensorId}): invalid value "${rawValue}" - not controlling scene lighting`,
          );
          return;
        }
        // Get sensor manager to check sensor configuration
        const sensorManager = sceneThingManagers["things"]["sensor"]["obj"];

        // Only control scene lighting if sensor area is set to "scene" (whole scene)
        if (
          sensorManager &&
          sensorManager.sceneSensors &&
          sensorManager.sceneSensors[sensorId]
        ) {
          const sensor = sensorManager.sceneSensors[sensorId];
          const sensorArea = sensor.region && sensor.region.area;

          // Only control lighting for sensors with area set to "scene"
          // Don't control lighting for localized sensors ("circle", "poly") or any other value
          if (sensorArea !== "scene") {
            console.log(
              `Light sensor (${sensorId}): area="${sensorArea}" - not controlling scene lighting (only "scene" area sensors affect ambient light)`,
            );
            return;
          }
        } else {
          // If sensor not found in manager, log warning but don't control lighting
          console.warn(
            `Light sensor (${sensorId}): sensor not found in SensorManager - not controlling scene lighting`,
          );
          return;
        }

        // Convert lux to intensity: 500 lux = 1.0 intensity, 1500 lux = 3.0 intensity
        // Sensor should report values in lux (SI unit for illuminance)
        let intensity = value / 500;

        // Clamp to configured range
        intensity = Math.max(
          MIN_LIGHT_INTENSITY,
          Math.min(MAX_LIGHT_INTENSITY, intensity),
        );

        // Update ambient light and renderer exposure
        lightIntensity = intensity;
        ambientLight.intensity = intensity;
        renderer.toneMappingExposure = intensity;
        panelSettings["light intensity"] = intensity;

        // Update GUI display
        panel.controllersRecursive().forEach((controller) => {
          if (controller.property === "light intensity") {
            controller.updateDisplay();
          }
        });

        console.log(
          `Light sensor (${sensorId}): value=${value} -> intensity=${intensity.toFixed(3)}`,
        );
      }
    } catch (error) {
      console.error("Error processing singleton sensor data:", error);
    }
  }

  function autoCalibrationSetup(cameraManager, mqttReady) {
    if (!isStaff) return;
    if (document.getElementById("camera_calib_strategy").value == "Manual") {
      for (const key in cameraManager.sceneCameras) {
        if (key !== "undefined") {
          cameraManager.sceneCameras[key].hideAutoCalibrateButton();
        }
      }
      return;
    }

    registerSceneFor3DView(
      sceneID,
      cameraManager.sceneCameras,
      toast,
      mqttReady,
    );
  }

  function handleMQTTMessage(topic, data) {
    let msg = {};
    try {
      msg = JSON.parse(data);
    } catch (error) {
      msg = String(data);
    }

    // Handle singleton sensor data (e.g., light sensors)
    if (topic.includes("/data/sensor/")) {
      handleSingletonSensorData(msg, topic);
      return;
    }

    if (topic.includes(CONSTANTS.DATA_REGULATED)) {
      cameraManager = sceneThingManagers["things"]["camera"]["obj"];
      if (cameraManager) {
        cameraManager.updatePoses(msg.cameras);
      }
      if (showTrackedObjects) {
        // Plot the marks
        assetManager.plot(msg);
      }
    } else if (topic.includes(CONSTANTS.CMD_DATABASE)) {
      assetManager.loadAssets(gltfLoader, true);
      cameraManager = sceneThingManagers["things"]["camera"]["obj"];
      if (cameraManager) {
        cameraManager
          .syncWithDatabase(
            sceneThingManagers.things.camera,
            client,
            appName,
            isVARunning,
          )
          .then(({ added, removed }) => {
            if (added.length || removed.length) {
              refreshGlobalCameraPanelControls();
            }
            cameraManager.refresh(client, appName + CONSTANTS.CMD_CAMERA);
          })
          .catch((err) => console.error("Camera sync failed:", err));
      }
    } else if (topic.includes(CONSTANTS.IMAGE_CAMERA)) {
      const id = topic.split("camera/")[1];
      cameraManager = sceneThingManagers["things"]["camera"]["obj"];
      if (cameraManager && cameraManager.sceneCameras.hasOwnProperty(id)) {
        cameraManager.sceneCameras[id].projectCameraCapture(
          "data:image/png;base64," + msg.image,
          msg,
        );
        if (
          cameraManager.sceneCameras[id].projectFrame &&
          !cameraManager.sceneCameras[id].pauseVideo
        ) {
          client.publish(appName + CONSTANTS.CMD_CAMERA + id, "getimage");
        }
      }
    } else if (topic.includes(CONSTANTS.POINTCLOUD_CAMERA)) {
      const id = topic.split("camera/")[1];
      cameraManager = sceneThingManagers["things"]["camera"]["obj"];
      if (cameraManager && cameraManager.sceneCameras.hasOwnProperty(id)) {
        cameraManager.sceneCameras[id].projectPointCloudCapture(msg);
      }
    } else if (topic.includes(CONSTANTS.DATA_CAMERA)) {
      const id = topic.split("/data/camera/")[1];
      cameraManager = sceneThingManagers["things"]["camera"]["obj"];
      if (cameraManager && cameraManager.sceneCameras.hasOwnProperty(id)) {
        cameraManager.sceneCameras[id].updateOptics(msg);
      }
    } else if (topic.includes(CONSTANTS.EVENT)) {
      let analyticsName = topic.split("/")[2];

      const childData = {
        name: msg["metadata"]["title"],
        points: msg["metadata"]["points"],
        area: msg["metadata"]["area"],
      };

      if (msg["metadata"]["fromSensor"]) {
        analyticsName = "sensor";
      }

      if ("radius" in msg["metadata"]) {
        childData["radius"] = msg["metadata"]["radius"];
        childData["x"] = msg["metadata"]["x"];
        childData["y"] = msg["metadata"]["y"];
      }

      const analyticsParams = sceneThingManagers.things[analyticsName];
      const currentThings = analyticsParams.obj.sceneThings;

      if (childData["name"] in currentThings) {
        const analyticsClass = analyticsParams.obj.thingObjects();

        const tempChildData = new analyticsClass[analyticsName](childData);
        tempChildData.height =
          sceneThingManagers["things"][analyticsName]["height"];
        tempChildData.setPoints();

        if (
          JSON.stringify(tempChildData.points) !==
          JSON.stringify(currentThings[childData["name"]].points)
        ) {
          currentThings[childData["name"]].updateShape(childData);
        }
      } else {
        analyticsParams.obj.add(childData);
        analyticsParams.obj.update(0, analyticsParams);
      }
    }
  }

  function getMeshToProjectOn() {
    let mesh = scene.getObjectByName("3d_scene");
    if (!mesh) {
      mesh = scene.getObjectByName("floor");
    }
    return mesh;
  }

  function subscribeToTracking() {
    client.subscribe($("#topic").val());
    console.log("Subscribed to " + $("#topic").val());
  }

  function initializeMQTTBroker(brokerField) {
    let host = window.location.hostname;
    let port = window.location.port;
    let broker = brokerField.value;
    let protocol = window.location.protocol;

    // If running HTTPS on a custom port, fix up the WSS connection string
    if (port && protocol === "https:") {
      broker = broker.replace("localhost", host + ":" + port);
    } else {
      // If running HTTPS without a port or HTTP in developer mode, fix up the host name only
      broker = broker.replace("localhost", host);
    }

    // Fix connection string for HTTP in developer mode
    if (protocol === "http:") {
      broker = broker.replace("wss:", "ws:");
      broker = broker.replace("/mqtt", ":1884");
    }

    document.getElementById("broker").value = broker;
  }

  const stats = Stats();
  stats.dom.style = "";
  stats.dom.id = "panel-stats";
  stats.dom.classList.add("stats");
  document.body.appendChild(stats.dom);

  function render() {
    if (resizeRendererToDisplaySize(renderer)) {
      const canvas = renderer.domElement;
      sceneViewCamera.aspect = canvas.clientWidth / canvas.clientHeight;
      sceneViewCamera.updateProjectionMatrix();
    }

    stats.update();
    renderer.render(scene, sceneViewCamera);
    if (assetManager) assetManager.renderLabels();
    requestAnimationFrame(render);
  }

  render();

  // Set the live view mode when toggle is clicked
  function enableLiveView() {
    // Trigger snapshots for each camera
    document.querySelectorAll(".camera").forEach(function (cam) {
      if (client) {
        client.publish(appName + CONSTANTS.CMD_CAMERA + cam.id, "getimage");
      }
    });
  }

  // Set the camera to 2D orthographic view
  function set2d() {
    let button2d = document.getElementById("2d-button");
    let button3d = document.getElementById("3d-button");

    button2d.classList.add("btn-primary");
    button2d.classList.remove("btn-secondary");
    button3d.classList.add("btn-secondary");
    button3d.classList.remove("btn-primary");

    orbitControls.enabled = false;
    sceneViewCamera = orthographicCamera;
    if (assetManager) assetManager.setCamera(orthographicCamera);
  }

  // Set the camera to 3D perspective view
  function set3d() {
    let button2d = document.getElementById("2d-button");
    let button3d = document.getElementById("3d-button");

    button2d.classList.remove("btn-primary");
    button2d.classList.add("btn-secondary");
    button3d.classList.remove("btn-secondary");
    button3d.classList.add("btn-primary");

    orbitControls.enabled = true;
    sceneViewCamera = perspectiveCamera;
    if (assetManager) assetManager.setCamera(perspectiveCamera);
  }

  // Reset the view to the default position (set with controls.saveState())
  function resetView() {
    orbitControls.reset();
  }

  // Handle click event on floor plane toggle
  function updateFloorPlaneVisible(event) {
    let floor = scene.getObjectByName("floor");
    let visible = event.target.checked;

    if (floor) floor["visible"] = visible;
    axesHelper["visible"] = visible;

    // Update local storage
    localStorage.setItem("showFloor", visible);
  }

  document.getElementById("2d-button").addEventListener("click", set2d);
  document.getElementById("3d-button").addEventListener("click", set3d);
  document.getElementById("reset").addEventListener("click", resetView);
  document
    .getElementById("plane-view")
    .addEventListener("change", updateFloorPlaneVisible);
}

main();
