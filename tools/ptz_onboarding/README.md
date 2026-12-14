<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Onboard a PTZ camera with AprilTags

These tools use AprilTags placed in the room to measure how **your** PTZ
camera sees **your** scene. The result is checked on new, independent
pictures and saved to the camera in SceneScape Manager only when you confirm.

**What is measured and saved to the camera in Manager:**

| Data               | Meaning                                                                  |
| ------------------ | ------------------------------------------------------------------------ |
| Lens (intrinsics)  | `fx`, `fy`, `cx`, `cy` and lens distortion                               |
| Home pose          | Where the camera is and where it looks in the scene at its home pan/tilt |
| PTZ movement model | The `ptz_calibration` block, see below                                   |

The PTZ movement model (`ptz_calibration`) contains, per pan and tilt axis:

- **Curve** — converts the camera's ONVIF pan/tilt values into rotation angles.
- **Axis** — the real rotation axis, which corrects a slightly tilted mount.
- **Backlash** — gear play when the camera changes direction, and the
  direction the camera always approaches home from.
- **Home position** and the camera's ONVIF **position space** (value ranges).

It also stores a unique `calibration_version`, the measured error
(`quality.reprojection_rms_px`) and `provenance` (which tool and data made it).

The **Positioning service** reads this model and calculates the camera's live
pose whenever it pans or tilts, so detections stay correctly placed on the map.
See:

- [Positioning Service](../../docs/user-guide/microservices/positioning/positioning.md) — how the live pose is computed and published.
- [PTZ calibration format](../../docs/user-guide/positioning-api-reference.md#ptz-calibration-json) — every field of `ptz_calibration`.
- [Onboard PTZ cameras](../../docs/user-guide/how-to-guides/calibrate-cameras/onboard-ptz-cameras.md) — general onboarding requirements and checking the live pose in the UI.

**Overview:**

```text
Place tags -> Create scene map -> Add camera + video stream -> Configure tool
  -> inspect -> check -> discover -> onboard -> review -> apply -> positioning
```

> **Warning:** `discover`, `onboard`, `verify` and `capture-*` physically move
> the camera. Stop everything else that moves the camera (patrols,
> auto-tracking, other software) while you work. Never run two onboarding jobs
> on one camera.

## Step 1: Place AprilTags in the room

- Print tags from the `tag36h11` family, all the **same size**, each ID used
  **once** in the scene. Mount them flat, without glare or wrinkles.
- The camera must see at least **6 tags** in every position you want to
  measure. More is better.
- Spread tags over the **whole picture** (including edges and corners) and at
  **different distances** from the camera. A small cluster of tags in one
  place is not enough to measure the lens.
- Fix the tags so they cannot move. Measure the printed tag size (black
  square edge) in meters.

## Step 2: Create the scene map

SceneScape finds each tag's position by detecting the tags in the scene map
itself, so the tags must be in place **before** you create the map, and must
be clearly visible in it when seen from above.

1. Scan the room with the tags in place (for example, a phone or tablet with
   LiDAR) and export a `.glb` file in meters.
2. In Manager, create a scene and upload the `.glb` as the scene map
   (recommended: it keeps each tag's real height).
3. Set **Calibration Type** to `AprilTag` and enter the tag size in meters.

> **Reminder:** a 2D top-down image (`.png`/`.jpg`) can be used as the scene
> map instead. Create it from the `.glb` as an orthographic top view and enter
> its pixels-per-meter scale, as described in
> [Generate Scene Floor Plan](../../docs/user-guide/how-to-guides/calibrate-cameras/autocalibrate-cameras-using-apriltags.md#4-generate-scene-floor-plan).
> With a 2D map every tag is treated as lying on the floor, so place all tags
> flat on the floor.

Details and screenshots: [AprilTag scene setup guide](../../docs/user-guide/how-to-guides/calibrate-cameras/autocalibrate-cameras-using-apriltags.md).
If the room, tags or map change later, repeat the onboarding.

## Step 3: Add the camera and its video stream

1. **Add the camera** to the scene in Manager. Note its **UID** (not the
   display name).
2. **Enter approximate lens values** `fx`, `fy`, `cx`, `cy` in Manager. A rough
   estimate is enough; the tool measures the real values. From the
   horizontal field of view (`hfov`, in radians):
   `fx = fy = width / (2 * tan(hfov / 2))`, `cx = width / 2`, `cy = height / 2`.
3. **Fix the camera settings**: one stream resolution, a fixed zoom, and
   autofocus off where possible. Do not change them during or after
   onboarding; if you do, onboard again.
4. **Start a video pipeline** for the camera. Adding a camera in Manager does
   not create one. Configure the pipeline server with:
   - the camera's RTSP address and RTSP account,
   - the **same UID** as in Manager,
   - your deployment's SceneScape publisher settings (broker, TLS certificate).

   Follow
   [How to Configure DL Streamer Video Pipeline](../../docs/user-guide/other-topics/how-to-configure-dlstreamer-video-pipeline.md):
   [Manual Video Pipeline Configuration](../../docs/user-guide/other-topics/how-to-configure-dlstreamer-video-pipeline.md#manual-video-pipeline-configuration-in-docker-compose-deployment)
   shows an RTSP pipeline example for Docker Compose; for Kubernetes, use the
   [camera calibration page](../../docs/user-guide/other-topics/how-to-configure-dlstreamer-video-pipeline.md#video-pipeline-configuration-in-ui-camera-calibration-page-in-kubernetes-deployment).
   How calibration images are requested and returned is described in
   [Camera Calibration Support](../../docs/user-guide/how-to-guides/integrate-cameras-and-sensors.md#camera-calibration-support).

   The pipeline must answer SceneScape calibration image requests
   (`getcalibrationimage`). Seeing live video or detections in Manager is not
   enough proof — the tool's `check` command (Step 6) tests this.

5. **Synchronize clocks** (NTP) between the computer that runs the tool and the
   pipeline host. The tool uses image timestamps to reject old frames.

Pipeline configuration files and logs can contain RTSP passwords: keep them
private and do not share them unredacted.

## Step 4: Install the tool

From the SceneScape repository root (Python 3.10+):

```sh
cd tools/ptz_onboarding
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
mkdir -p -m 700 local
cp camera.example.json local/camera.json
```

Everything in `local/` stays on your machine and is ignored by Git.

> **Note:** Python 3.13+ rejects CA certificates without a key usage
> extension (`CA cert does not include key usage extension`). If your
> SceneScape CA lacks it, create the environment with Python 3.12 instead:
> `python3.12 -m venv .venv`.

## Step 5: Fill in the configuration

### Accounts

The tool logs in to three places. Each login is stored in a small JSON file,
and `local/camera.json` only points to these files. Never paste passwords into
chat, command lines, screenshots or Git.

| Login to                                 | File                              | You need to                |
| ---------------------------------------- | --------------------------------- | -------------------------- |
| The camera (ONVIF, to move it)           | `local/camera-onvif.json`         | **Create it** (steps 1–2)  |
| SceneScape Manager (to read/save camera) | `manager/secrets/controller.auth` | Nothing, it already exists |
| SceneScape broker (to request images)    | `manager/secrets/browser.auth`    | Nothing, it already exists |

All commands below run in `tools/ptz_onboarding`.

**1. Prepare the camera account.** In the camera's web UI, enable ONVIF and
pick (or create) an account allowed to read the camera status and move it.

**2. Save the camera account.** Create the file in a text editor:

```sh
nano local/camera-onvif.json
```

Type your camera's ONVIF username and password, then save:

```json
{
  "username": "<camera ONVIF username>",
  "password": "<camera ONVIF password>"
}
```

Make the file readable only by you:

```sh
chmod 600 local/camera-onvif.json
```

The SceneScape account files were created when SceneScape was deployed;
`local/camera.json` (copied from `camera.example.json`) already points to them.

### `local/camera.json`

The example is pre-filled for a default Docker Compose deployment on the same
machine. Paths are relative to `local/camera.json` itself.

| Setting                 | Pre-filled value                                       | Change it?                                                 |
| ----------------------- | ------------------------------------------------------ | ---------------------------------------------------------- |
| `camera_uid`            | placeholder                                            | **Yes:** camera UID from Manager                           |
| `onvif.host`            | placeholder                                            | **Yes:** camera IP address                                 |
| `onvif.port`            | `80`                                                   | If your camera's ONVIF port differs                        |
| `onvif.profile_token`   | `null`                                                 | Only if `inspect` shows several PTZ profiles               |
| `manager_url`           | `https://web.scenescape.intel.com/api/v1`              | Only for a different deployment                            |
| `autocalibration_url`   | `https://autocalibration.scenescape.intel.com:8443/v1` | Only for a different deployment                            |
| `mqtt.host`, `port`     | `broker.scenescape.intel.com`, `1883`                  | Only for a different deployment                            |
| `ca_cert`, `*auth`      | `../../../manager/secrets/...`, `camera-onvif.json`    | Only if your files are elsewhere                           |
| `mqtt.max_clock_skew_s` | `0.1`                                                  | Maximum clock difference your NTP setup guarantees         |
| `max_rms_px`            | `12`                                                   | Your accepted average error; cannot exceed Manager's limit |
| `motion`                | empty                                                  | Filled in Step 6                                           |

The SceneScape host names exist only inside the Docker network. To reach them
from your machine, map them to the containers' addresses in `/etc/hosts`
(needs sudo), for example:

```sh
for s in web broker autocalibration; do
  echo "$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' scenescape-$s-1)  $s.scenescape.intel.com"
done
```

Add the printed lines to `/etc/hosts`. Container addresses can change after a
restart. Keep the host names: the tool always checks TLS certificates against
them; do not disable this.

**If your shell uses a proxy** (`HTTP_PROXY`/`HTTPS_PROXY` are set), exclude
the three host names and the camera IP from it, in every terminal you run the
tool in. Set both the upper- and lowercase variable: Python uses `no_proxy`
when it is set and ignores `NO_PROXY`. Replace `<camera-ip>`:

```sh
export NO_PROXY="$NO_PROXY,web.scenescape.intel.com,broker.scenescape.intel.com,autocalibration.scenescape.intel.com,<camera-ip>"
export no_proxy="$NO_PROXY"
echo "$no_proxy"
```

Without this, requests go through the proxy and may fail with
`CERTIFICATE_VERIFY_FAILED` or an ONVIF connection
error (camera). To make it permanent, add both lines with the full list
written out to `~/.bashrc`.

## Step 6: Choose safe camera positions

### 6a. Read the camera limits (no movement)

```sh
.venv/bin/python ptz.py --config local/camera.json inspect
```

This shows the PTZ profile(s), the current position and the camera's
advertised limits. If there are several PTZ profiles, copy the right one into
`onvif.profile_token`.

**All positions use the camera's own ONVIF units, not degrees.** Do not copy
values from another camera model.

### 6b. Fill in the `motion` section

Move the camera (with its own UI) to a good **home** view where many tags are
visible. Then set:

| Field                                            | What to enter                                                                                    |
| ------------------------------------------------ | ------------------------------------------------------------------------------------------------ |
| `home`                                           | `[pan, tilt]` of the home view. Keep it away from the travel ends                                |
| `pan_range`, `tilt_range`                        | `[min, max]` the camera may **safely** move to. Stay inside the advertised limits                |
| `approach`                                       | Direction the camera always arrives at home from, per axis: `increasing` or `decreasing`         |
| `approach_offset`                                | How far (positive) to go past home before arriving; large enough to take up gear play (backlash) |
| `settle_s`                                       | Seconds to wait after arriving before taking a picture; increase for slow cameras                |
| `timeout_s`, `tolerance`                         | Time allowed to reach a position, and how close counts as arrived                                |
| `lens_pan`, `lens_tilt`, `pan_path`, `tilt_path` | Leave empty `[]` — `discover` fills them in                                                      |

Choose a continuous area; full-circle wrap-around is not supported.

### 6c. Test the setup (no movement)

```sh
.venv/bin/python ptz.py --config local/camera.json check
```

This checks accounts, connections, a fresh camera image and that enough tags
are found at the current position. Fix any error before continuing.

## Step 7: Find where tags are visible (moves the camera)

```sh
.venv/bin/python ptz.py --config local/camera.json discover \
  --output-dir local/coverage-01 --steps 5 --yes
```

The camera visits a grid of positions **inside your safe limits** (`--steps`
3–9 per axis; more steps take longer) and records where at least 6 tags are
seen. It then returns home and writes:

- `coverage.json` — every visited position and how many tags were found.
- `camera.discovered.json` — a **new** config with measurement positions
  filled in. Your original `camera.json` is not changed.

Review both files. Use `camera.discovered.json` for all following steps.
Positions without enough tags are skipped and listed in a warning with tips;
your limits are never changed. Only the area where tags were seen is measured.
If discovery finds no usable area around home, add tags or choose a different
home — do not just widen the safe limits.

## Step 8: Measure the camera (moves the camera)

```sh
.venv/bin/python ptz.py --config local/coverage-01/camera.discovered.json onboard \
  --output-dir local/run-01 --yes
```

This measures the lens, then the pan/tilt movement, and finally checks the
result on a **new** set of pictures. Manager is **not** changed. Use a new
output directory for each run.

It runs three capture rounds, one after another. Each prints `N/total: X matched
points` per position and returns home at the end:

| Round       | Positions                            |
| ----------- | ------------------------------------ |
| 1. Lens     | `len(lens_pan) × len(lens_tilt)`     |
| 2. Pan/tilt | `1 + len(pan_path) + len(tilt_path)` |
| 3. Check    | same as round 2, captured again      |

For example, 5 × 6 lens positions and 12 + 14 path offsets give
30 + 27 + 27 = 84 positions. Each position takes the move time plus `settle_s`
plus tag detection. Do not move the camera or interrupt the run; if it stops,
start again with a new output directory.

## Step 9: Review the results

| File                                    | What to look at                                                |
| --------------------------------------- | -------------------------------------------------------------- |
| `lens-capture.json`, `ptz-capture.json` | Positions visited and tags found                               |
| `lens.json`                             | Measured lens values and whether they were accepted            |
| `model.json`                            | Home pose and `ptz_calibration` (curves, axes, backlash)       |
| `verification.json`                     | **Final check:** average error (RMS) and worst error in pixels |

The result is good when `verification.json` passes your `max_rms_px`. Also
look at the worst single-point error. Accuracy is only proven for the area
where tags were seen, at the measured zoom.

## Step 10: Save to Manager

Manager only accepts a PTZ model if its error limit
`PTZ_CALIBRATION_RESIDUAL_THRESHOLD_PX` is set (see
[Manager Import Threshold](../../docs/user-guide/positioning-api-reference.md#manager-import-threshold)).
With Docker Compose, the limit is lost if the variable is not set when
SceneScape starts. Check it:

```sh
docker exec scenescape-web-1 printenv PTZ_CALIBRATION_RESIDUAL_THRESHOLD_PX
```

and if nothing is printed, restart Manager with the limit (from the repository root):

```sh
PTZ_CALIBRATION_RESIDUAL_THRESHOLD_PX=12.0 docker compose --profile controller up -d web
```

Your `max_rms_px` must not be larger than this limit.

The camera must be at home with the same zoom as during measurement.
`onboard` leaves it there, but check before importing (no movement):

```sh
.venv/bin/python ptz.py --config local/camera.json inspect
python3 -c 'import json; m = json.load(open("local/run-01/model.json")); print("home", m["home"], "zoom", m["zoom"])'
```

`pan`, `tilt` and `zoom` from `inspect` must match the printed home and zoom.
If not, do not move the camera by hand: run `verify` (moves the camera and
returns it to home the calibrated way), then use its new verification file in
`apply`:

```sh
.venv/bin/python ptz.py --config local/coverage-01/camera.discovered.json verify \
  --model local/run-01/model.json --output local/run-01/verification-2.json --yes
```

```sh
.venv/bin/python ptz.py --config local/coverage-01/camera.discovered.json apply \
  --model local/run-01/model.json \
  --verification local/run-01/verification.json \
  --backup local/run-01/manager-before.json --yes
```

This re-checks the result, saves the camera's previous calibration to the
backup file, then writes the lens values, home pose and PTZ model to Manager in
one request and reads them back. It refuses if anything changed since
measurement (camera, scene, zoom, position) or the error is above your limit.

To undo, restore the values from the backup file in Manager. If the network
fails during `apply`, check the camera in Manager before retrying. To retry
`apply`, use a new `--backup` file name: existing files are never overwritten.

## Step 11: Turn on live positioning for the camera

The Positioning service calculates the camera's live pose from the imported
model, but only for cameras it is configured for. Generate its setup (no
camera movement, no repository files changed):

```sh
.venv/bin/python ptz.py --config local/camera.json positioning \
  --output-dir local/positioning-01
```

This writes `positioning.json` (the camera as an ONVIF source),
`positioning-assignments.json` (existing assignments plus this camera),
`ptz-consumer-config.json` (Controller limits) and `compose.positioning.yml`,
which mounts these files and your `local/camera-onvif.json` into the
containers and turns on PTZ pose use in the Controller
(`CONTROLLER_PTZ_ENABLED`, see
[PTZ Pose Consumption](../../docs/user-guide/microservices/controller/ptz-pose-consumption.md)).
Without it, the Controller places detections as if the camera were always at
home. It prints the command to start them; for Docker Compose, from the
repository root:

```sh
docker compose -f docker-compose.yml \
  -f tools/ptz_onboarding/local/positioning-01/compose.positioning.yml \
  --profile controller up -d --no-deps positioning scene
docker logs scenescape-positioning-1
docker logs scenescape-scene-1
```

The Positioning log must show `PTZ source <camera-uid> connected` and then
`ready (stationary)` with your `calibration_version`. The Controller log must
show `PTZ pose consumption: ENFORCE mode`, and after each move
`PTZ camera <camera-uid>: pose applied (enforce)`. The Controller limits are
the documented starting values; measure your pipeline latency and adjust
`max_detection_pipeline_latency_s` if needed. Add the same `-f` file
whenever you restart SceneScape with Docker Compose, otherwise Positioning
starts without the camera. For Kubernetes, use the generated values in the
`positioning.*` Helm values instead; see
[Positioning Service](../../docs/user-guide/microservices/positioning/positioning.md#deploy).

## Troubleshooting

| Problem                             | What to do                                                                                        |
| ----------------------------------- | ------------------------------------------------------------------------------------------------- |
| `ONVIF connection ... failed`       | Add the camera IP to `NO_PROXY` and `no_proxy` (Step 5); check the ONVIF account, port and clock  |
| `check` gets no image               | Check pipeline is running, UID matches, broker address/port and accounts                          |
| Frames rejected as old / future     | Fix NTP clock sync; increase `settle_s`; reduce stream buffering                                  |
| Too few tags found                  | Add tags, improve lighting, check tag size and map in Manager                                     |
| Lens result not accepted            | Add tags near image edges and at different distances                                              |
| Error (RMS) too high                | Check captures and map; measure a larger area. Do not just raise the limit                        |
| Backlash not fully taken up         | Increase `approach_offset`                                                                        |
| `apply`: `threshold_not_configured` | Set Manager's `PTZ_CALIBRATION_RESIDUAL_THRESHOLD_PX` (Step 10), then retry with a new `--backup` |
| `CERTIFICATE_VERIFY_FAILED`         | Usually the proxy: set `NO_PROXY` and `no_proxy` as in Step 5. Never disable verification         |
| Other TLS/certificate error         | Use host names matching the certificates and a correctly issued CA                                |

Onboard again after moving the camera, changing lens, zoom, resolution,
firmware, or the scene/tags.

## Advanced

### Run single steps

```sh
.venv/bin/python ptz.py --config local/camera.json capture-lens --output local/views.json --yes
.venv/bin/python ptz.py --config local/camera.json fit-lens --input local/views.json --output local/lens.json
.venv/bin/python ptz.py --config local/camera.json capture-ptz --output local/ptz.json --yes
.venv/bin/python ptz.py --config local/camera.json fit-ptz \
  --input local/ptz.json --lens local/lens.json --output local/model.json
.venv/bin/python ptz.py --config local/camera.json verify \
  --model local/model.json --output local/verification.json --yes
```

`fit-*` commands work offline (no camera or services). Use
`fit-ptz --degree 2` only with wide coverage. Existing files are never
overwritten.

### Setting the `motion` lists by hand

Instead of `discover`, you can fill these yourself:

- `lens_pan`, `lens_tilt`: absolute positions forming a grid — at least 2
  values each and 6 positions total — that move tags across the whole image.
- `pan_path`, `tilt_path`: **offsets from home** visited in order, going both
  ways and ending at `0`, for example `[0, -d, -2*d, -d, 0, d, 2*d, d, 0]`
  with numbers chosen for your camera (at least 3 distinct values).

### Model limits

The default fit assumes square pixels, a centered image, one distortion term,
linear pan/tilt movement, a pan axis within about 30° of vertical and up to 6°
of backlash per axis. The result is checked against AprilTag points only, not
live tracking.

## Offline tests and provenance

```sh
.venv/bin/python -m unittest discover -s tests -v
```

Lens and PTZ fitting algorithms originate from
`test-tools/ptz-lab/ptz_tools/tools/calibrate_intrinsics.py` and
`fit_ptz_curves.py` in the CI repository (lab provenance: PoC
`demo-room-igk3-ptz`, `f96ec293`). Original Apache-2.0 SPDX headers are retained.
The controlled home approach replaces the legacy fit's unconstrained initial
backlash state. The optimizer uses signed pixel-coordinate residuals rather
than non-smooth point-error magnitudes. No source checkout is required after
copying these tools.
