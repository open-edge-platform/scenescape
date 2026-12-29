# Use Scenescape 3D UI for Camera Calibration

This guide provides step-by-step instructions to use the Scenescape 3D UI to manage and calibrate cameras in a 3D scene. By completing this guide, you will:

- Navigate the 3D UI.
- Add, modify, or delete cameras.
- Calibrate cameras interactively within a 3D scene.

This task is important for developers or customers using Scenescape to visually manage and align camera data with 3D environments. If you're new to Scenescape, see the [Scenescape README](https://github.com/open-edge-platform/scenescape/blob/main/README.md).

## Prerequisites

Before you begin:

- **Scenescape Installed**: Scenescape must be installed and accessible via your browser.
- **3D Scene Loaded**: A glTF/GLB file should be uploaded and attached to a scene.
- **Permissions**: Ensure you have permissions to create or modify camera data.

## Steps to Use the 3D UI

### Step 1: Launch the 3D UI

1. Log in to Scenescape.
2. On the homepage, identify a scene and click its `3D` button.

   ![Homepage](../../_assets/ui/homepage.png "homepage")

3. You will be directed to the 3D UI view.

   ![3D UI](../../_assets/ui/3d-ui.png "3d ui")

   **Expected Results**:
   - Scene loads with camera icons, tracked objects, and a glTF/GLB background.
   - Click the scene name or the wrench control to return to the 2D scene detail page. Camera wrench links open the 2D calibrate workspace for that camera.

### Step 2: Add or Modify a Camera

1. Click on `Add Camera` to place a new camera.
2. Select a camera by clicking its icon in the scene.
3. Use transform tools to rotate or move the camera.

   ![camera-controls](../../_assets/ui/camera-controls.png "camera controls")
   **Camera Settings (all cameras)**:
   - **project all sensors**: Turn projections on or off for every camera and LiDAR/radar sensor at once.
   - **all sensors opacity**: Set projection transparency for every camera and
     LiDAR/radar point cloud at once (default 80%). Point size is set per point
     cloud sensor in its own control panel.

   **Camera Control Panel Options**:
   - **name**: Assign a custom name.
   - **show sensor**: Toggle visibility of the camera or LiDAR frustum/mesh in the 3D scene.
   - **scene camera**: Set view to this camera's perspective (cameras only; not shown for LiDAR/radar).
   - **toggle rotate/translate**: Switch between rotation and translation tools.
   - **project frame**: Display camera frame projected into the 3D scene.
   - **pause video**: Pause live camera feed.
   - **opacity**: Adjust projection transparency (default 80%).
   - **extrinsics/intrinsics/distortion**: Configure camera settings.
   - **save camera**: Persist the current camera configuration.
   - **delete camera**: Remove selected camera.

### Step 3: Calibrate the Camera

1. Ensure camera is facing the scene for proper projection.
2. Enable `project frame`.
   ![project-frame](../../_assets/ui/project-frame.png "project frame")

3. Double-click on the projected image area to create a calibration point. Repeat until four points are added.
   ![calib-point-creation](../../_assets/ui/calib-point-creation.png "calibration point creation")

4. Drag the calibration spheres to align the projection with the 3D scene.
   ![camera-calibrated](../../_assets/ui/camera-calibrated.png "camera calibrated")

5. Click save to persist the calibration.
6. Open **Details** in the calibrate toolbar. Leave **Pose locked** checked in
   the dialog for fixed cameras so MQTT messages cannot override stored
   calibration. Uncheck it for handheld or other cameras that publish live
   extrinsics and optics. See
   [Camera Pose Lock](../../api-reference.md#camera-pose-lock).
   The **Fit** chip shows the fit RMS in pixels. Select it to open the Details dialog.

   **Tips**:
   - Choose distinct, identifiable image features.
   - Space calibration points apart for better accuracy.

   **PTZ cameras**: A camera with a `ptz_calibration` block follows its live pan
   and tilt in the 3D view. Auto Calibrate and Save are blocked while the camera
   is away from home or moving, so calibrate it at its home position. See
   [Check the Live Pose in the UI](./onboard-ptz-cameras.md#8-check-the-live-pose-in-the-ui).

## Configuration Options

| Parameter           | Purpose                                                                       | Expected Values                                              |
| ------------------- | ----------------------------------------------------------------------------- | ------------------------------------------------------------ |
| camera_name         | Custom label for the camera                                                   | String                                                       |
| Pose locked         | Calibrate Details dialog; ignore live MQTT extrinsics and optics when checked | Checked (locked) or unchecked (unlocked)                     |
| extrinsics          | Camera position and orientation                                               | Matrix or 3D transform values                                |
| intrinsics          | Lens configuration                                                            | fx, fy, cx, cy, etc.                                         |
| distortion          | Lens distortion coefficients                                                  | k1, k2, p1, p2, etc.                                         |
| opacity             | Transparency of projected image                                               | 0.0 (transparent) to 1.0 (solid); default 0.8                |
| project all sensors | Toggle projections for all cameras and LiDAR/radar sensors                    | On / Off                                                     |
| all sensors opacity | Set projection opacity for all cameras and point clouds                       | 0–100 (percent); default 80                                  |
| project point cloud | Show live sensor point cloud in the 3D scene                                  | On / Off (requires a publisher that answers `getpointcloud`) |
| point size          | Rendered size of each cloud point                                             | metres (default 0.12)                                        |
| point cloud opacity | Transparency of the point cloud                                               | 0–100 (percent); default 85                                  |

## Troubleshooting

1. **Issue: If you use 3D UI Camera Calibration, the 8-points in 2D UI Camera Calibration will no longer be consistent with the current pose.**

2. **Issue: A point-correspondence camera appears far above or below the scene.**

   Check the saved point matches, lens intrinsics, and distortion coefficients.
   The shared pose solver rejects outliers with RANSAC and initializes iterative
   refinement from that estimated pose. This preserves the useful starting
   solution when removing a point makes the remaining geometry poorly
   conditioned. It applies to both manual and AprilTag-generated point matches.
   Inspect reprojection error and the physical camera location before saving;
   a finite pose alone does not establish a correct calibration.
   The 2D calibration page uses a separate fitting endpoint. With all lens
   parameters locked (including locks imposed by the point count), it uses
   SQPNP to initialize a pose-only iterative reprojection refinement rather
   than recalibrating the lens with `calibrateCamera`, avoiding its unstable
   pose initialization.
   A low fit RMS with no visible projection can also indicate a preview
   handoff error: the 2D page must convert the fitted translation from scaled
   map coordinates to viewport metres and retain that fit across video frames.
   When the image resolution changes, the updated principal point is retained
   for Save even after the preview fit completes.

## Supporting Resources

- [Scenescape README](https://github.com/open-edge-platform/scenescape/blob/main/README.md)
