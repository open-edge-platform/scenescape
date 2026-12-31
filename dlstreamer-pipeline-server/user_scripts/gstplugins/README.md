# Scenescape GStreamer plugins

This folder contains Scenescape's custom GStreamer elements used by the DL
Streamer Pipeline Server. These are **not standalone scripts** — they are
GStreamer plugins meant to be loaded in runtime.

For working, end-to-end usage, see the example pipeline, e.g. [queuing-config.json](../../../sample_data/demo_scenes/Queuing/queuing-config.json),
the video-source compose file [compose.queuing-video.yml](../../../sample_data/demo_scenes/Queuing/compose.queuing-video.yml),
and the main [docker-compose.yml](../../../docker-compose.yml)

## sscape_rtsp_export

Sink that encodes frames to H.264 (`openh264enc`, keyframe every ~1 s) and serves
them at `rtsp://<host>:<port>/<camera-id>` for Stream Manager. RTCP sender reports
carry the frame time set by `sscape_timestamp_capture` (the `timestamp` published
over MQTT), rounded to a fixed frame-rate grid (error up to half a frame interval)
because Stream Manager requires regular RTP timestamps. Place it on a `tee` branch after
`sscape_timestamp_capture`. Frames are dropped while no client is connected. The
stream has no authentication; keep the port on an isolated network.

| Property    | Default | Description                                                                           |
| ----------- | ------- | ------------------------------------------------------------------------------------- |
| `camera-id` | (none)  | Mount path and Stream Manager `sensor_id`; must match `^[A-Za-z0-9][A-Za-z0-9._:-]*$` |
| `port`      | `8555`  | RTSP port; distinct per pipeline (DLSPS validates each pipeline in its own process)   |

```text
... ! sscape_timestamp_capture name=timesync ! tee name=t
  ! queue leaky=downstream max-size-buffers=5 ! sscape_rtsp_export camera-id=cam1 port=8555
  t. ! queue ! gvadetect ... ! appsink sync=true
```

Keep `appsink` at the end of the pipeline string and set `camera-id` inline, not as a DLSPS
pipeline parameter: DLSPS appends injected properties to an element block up to the next
`!`, which would land after the following `t.` reference.

To enable it in the Queuing demo, see
[Export camera video over RTSP for Stream Manager](../../../docs/user-guide/other-topics/how-to-configure-dlstreamer-video-pipeline.md#export-camera-video-over-rtsp-for-stream-manager).
