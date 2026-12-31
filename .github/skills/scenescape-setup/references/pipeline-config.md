<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# DLStreamer Pipeline Config

Bootstrap sparse-checkouts `model-proc-files/`, `mosquitto/`, and `user_scripts/` from the
upstream Scenescape repo into `<deploy_dir>/dlstreamer-pipeline-server/`.

`user_scripts/gstplugins/` holds the native GStreamer Python plugins that replace the former
`gvapython` + `sscape_adapter.py` path:

| Plugin file                                    | Element name                         | Role                                        |
| ---------------------------------------------- | ------------------------------------ | ------------------------------------------- |
| `sscape_post_decode_timestamp_capture.py`      | `sscape_timestamp_capture`           | NTP / frame timestamp capture (`timesync`)  |
| `sscape_post_inference_data_publish.py`        | `sscape_post_inference_data_publish` | MQTT metadata publish (`datapublisher`)     |
| `sscape_track_annotation.py`                   | (imported by datapublisher)          | GID label parsing, synchronization, drawing |
| `sscape_policies.py` / `sscape_3d_detector.py` | (imported by datapublisher)          | Metadata generation policies                |

Compose mounts those files into
`/opt/intel/dlstreamer/gstreamer/lib/gstreamer-1.0/python/` so GStreamer can load them as
elements — see [docker-compose-template.md](../assets/docker-compose-template.md).

`adapt_pipeline_config.py` **generates** `<deploy_dir>/dlstreamer-pipeline-server/pipeline-config.json`
from `deploy-inputs.json` using the specification below. No upstream `queuing-config.json` is
fetched or required.

## Output

Top-level shape:

```json
{
  "config": {
    "logging": { "C_LOG_LEVEL": "INFO", "PY_LOG_LEVEL": "INFO" },
    "pipelines": [
      /* one entry per camera */
    ]
  }
}
```

## Per-camera pipeline entry

For each `(camera_id, rtsp_url)` in `deploy-inputs.json`:

| Field                | Value                                                 |
| -------------------- | ----------------------------------------------------- |
| `name`               | User's `camera_id`                                    |
| `source`             | `gstreamer`                                           |
| `auto_start`         | `true`                                                |
| `pipeline`           | GStreamer string below with `{rtsp_url}` substituted  |
| `parameters`         | Element property schema (same for every camera)       |
| `payload.parameters` | Runtime defaults below with `{camera_id}` substituted |

### GStreamer pipeline

```
rtspsrc location={rtsp_url} add-reference-timestamp-meta=true latency=200
! rtph264depay ! h264parse ! avdec_h264 ! videoconvert ! video/x-raw,format=BGR
! sscape_timestamp_capture name=timesync ntp-server=ntpserv
! gvadetect
  model=/home/pipeline-server/models/huggingface/OpenVINO_yolox_s-int8-ov/yolox_s.xml
  threshold=0.9
! gvametaconvert add-tensor-data=true name=metaconvert
! sscape_post_inference_data_publish name=datapublisher
! gvametapublish name=destination method=file file-path=/dev/null ! appsink sync=true
```

### Payload defaults

Parameters map directly to native GST element properties (no nested `kwarg` JSON blobs):

```json
{
  "ntp_config": "ntpserv",
  "frame_ntp_config": false,
  "cameraid": "{camera_id}",
  "metadatagenpolicy": "detectionPolicy",
  "detection_labels": "person"
}
```

| Payload key         | Element         | GST property              | Notes                                     |
| ------------------- | --------------- | ------------------------- | ----------------------------------------- |
| `ntp_config`        | `timesync`      | `ntp-server`              | string; matches `ntpserv` compose service |
| `frame_ntp_config`  | `timesync`      | `use-frame-ntp-timestamp` | boolean                                   |
| `cameraid`          | `datapublisher` | `cameraid`                | string                                    |
| `metadatagenpolicy` | `datapublisher` | `metadatagenpolicy`       | string                                    |
| `publish_image`     | `datapublisher` | `publish-image`           | boolean (optional; default false)         |
| `detection_labels`  | `datapublisher` | `detection-labels`        | comma-separated string, not a JSON array  |

## Manual re-run

```bash
python3 <skill-dir>/scripts/adapt_pipeline_config.py \
  --deploy-dir <deploy_dir> \
  --from-deploy-inputs
```

## Notes

- Model: `OpenVINO/yolox_s-int8-ov` via `scripts/download_model.py`
- External RTSP sources must be reachable from the Scenescape Docker network
- GPU/WSL2 segfaults with dual pipelines: see repo `queuing-config-gpu.json` / sample compose
- Local video files (folder or explicit list) instead of live RTSP cameras: see
  [video-file-input.md](./video-file-input.md) / [video-file-publishing.md](./video-file-publishing.md)
  — they are looped through an internal RTSP
  re-streamer, so this file's spec applies unchanged once `deploy-inputs.json` is written.
- RTSP export for Stream Manager (`sscape_rtsp_export`) is opt-in and not generated by
  `adapt_pipeline_config.py`. Add it only on request: `tee` after `sscape_timestamp_capture`,
  export branch first with inline `camera-id=` and a distinct `port=` per camera, `appsink`
  last, and publish the ports in compose. Reference:
  `sample_data/demo_scenes/Queuing/queuing-config-rtsp-export.json` +
  `compose.queuing-rtsp-export.yml`; docs section "Export camera video over RTSP for
  Stream Manager" in `how-to-configure-dlstreamer-video-pipeline.md`.
- Canonical upstream examples: `sample_data/demo_scenes/Queuing/queuing-config.json` and
  `docs/user-guide/other-topics/how-to-configure-dlstreamer-video-pipeline.md`
- `scripts/download_model.py` fetches the model via the **Model Download Microservice**
  (`intel/model-download` container REST API). The model name/hub
  (`OpenVINO/yolox_s-int8-ov`/`huggingface`) is still hardcoded; making it configurable via a
  `model_id`/`model_hub` deploy input is tracked in
  `.github/plans/plan-modelDownloaderMigration.prompt.md`.

## Unsupported: swapping the detection model before configurable support lands

Not supported by this skill's bootstrap path — use only when the user explicitly needs a
different detector before the `model_id`/`model_hub` deploy input exists. Prefer waiting for
that work when possible.

Two non-obvious constraints:

1. **DL Streamer `gvadetect` can run YOLOv8** when the model-proc JSON sets
   `"converter": "yolo_v8"`. Upstream examples live outside Scenescape, e.g.
   `open-edge-platform/dlstreamer` → `samples/gstreamer/model_proc/public/yolo-v8.json`.
2. **`video-analytics` cannot gain new bind-mount destinations.** Creating a mount for a path
   that does not already exist in the container fails with a read-only-rootfs/`mkdirat` error.
   Drop custom weights/proc JSON into a host directory that is **already** mounted (this skill
   mounts `./dlstreamer-pipeline-server/model-proc-files` →
   `/home/pipeline-server/model-proc-files`). Point `gvadetect`'s `model=` / `model-proc=` at
   those existing paths in `pipeline-config.json`, then recreate `video-analytics`. Do **not**
   add a new volume target under `/home/pipeline-server/models/...` for a one-off custom tree.

After editing the generated pipeline config, regenerate carefully (a later
`adapt_pipeline_config.py` run will overwrite custom model paths) or re-apply the swap after
bootstrap.
