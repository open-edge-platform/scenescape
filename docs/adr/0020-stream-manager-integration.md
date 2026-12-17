<!-- SPDX-FileCopyrightText: (C) 2026 Intel Corporation -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

# ADR 20: Scenescape and Stream Manager Integration

- **Author(s)**: [Mikolaj Kasprzak](https://github.com/MikolajKasprzak)
- **Date**: 2026-12-15
- **Status**: `Proposed`

## Context

Stream Manager records camera video and returns frames by UTC time. To show the video
behind a Scenescape detection, the camera stream and the Scenescape output must use the
same time.

Stream Manager is used unmodified. It reads frame time only from RTCP sender reports of
an RTSP stream (TCP, one H.264/H.265 track, no credentials). The time must be
continuous; a jump of more than 1 s fails the stream.

Today `sscape_timestamp_capture` takes the frame time from the camera NTP time when
available, otherwise from host time corrected by an NTP offset, and publishes it over
MQTT.

Verified with GStreamer 1.28.8 (the version used by DL Streamer and DLSPS):

- By default `rtpbin` writes the host wall clock at send time into RTCP sender
  reports. The camera time in `GstReferenceTimestampMeta` is ignored.
- The DLSPS RTSP output replaces buffer PTS with push time and exposes no `rtpbin`
  settings, so it cannot carry frame time.
- Frame time reaches the sender reports (within about 1 ms) when `rtpbin` has
  `rtcp-sync-send-time=false` and the PTS at the payloader input is set so that it maps
  to the frame time.
- `GstReferenceTimestampMeta` and PTS pass unchanged through `openh264enc` and
  `h264parse`.

## Decision

### Two timestamp modes, chosen automatically

| Camera     | Frame time                                      | Exported stream                       |
| ---------- | ----------------------------------------------- | ------------------------------------- |
| Has NTP    | Camera time (`add-reference-timestamp-meta`)    | Camera video forwarded without encode |
| Has no NTP | Host time after decode, corrected by NTP offset | Decoded video encoded to H.264        |

- The mode is selected once when the pipeline starts and never changes while it runs.
- The mode is added to the camera detection message.
- The same frame time goes to MQTT and to the RTCP sender reports of the exported
  stream.

The export path follows where the frame time is known:

- With NTP, `rtspsrc` attaches the camera time to the compressed buffers before
  decode. The export branch is split off before the decoder and forwards the camera
  video as is: no quality loss and no encode cost.
- Without NTP, the time is assigned by `sscape_timestamp_capture` after decode. The
  compressed buffers do not have it, so the export branch takes the decoded frames
  and encodes them. This keeps one source of time, `sscape_timestamp_capture`, and
  keeps the export a single linear branch.

### Scenescape RTSP export

The DLSPS RTSP output is not used. Scenescape adds its own GStreamer Python element in
`dlstreamer-pipeline-server/user_scripts/gstplugins/` that serves the stream with
GstRtspServer and:

- sets `rtcp-sync-send-time=false` on `rtpbin`;
- sets the PTS at the payloader input from the frame time.

The frame time is taken from the value published over MQTT, so the NTP offset of
`sscape_timestamp_capture` cancels out and the host clock does not need to be stepped.

- Each camera can be exported at `rtsp://<dlsps-host>:<port>/<camera_id>`; export is
  opt-in per camera.
- The camera ID is the RTSP path and the Stream Manager `sensor_id`.
- The operator registers the stream in Stream Manager (`POST /v1/streams`).
- The export is reachable only inside the deployment network, because Stream Manager
  cannot send credentials.

### Correlation:

Every tracked object in Scenescape output carries a reference to the camera frame
that last measured it:

```json
"frame": {
  "camera_id": "cam1",
  "timestamp": "2026-12-15T10:00:00.123Z",
  "bounding_box_px": { "x": 10, "y": 20, "width": 50, "height": 120 }
}
```

- `camera_id`, `timestamp`, and `bounding_box_px` come from the last detection that
  updated the object. They are not changed when the object is only predicted.
- Controller: taken from `MovingObject.vectors[0]` and `boundingBoxPixels`.
- Tracker service: each detection is tagged with these values in RobotVision
  `attributes` in `toTrackerInputs`, and read back in `convert_tracks`. RobotVision
  replaces track attributes with the measurement's on every correction and keeps them
  during prediction (verified by test), so no RobotVision change is needed. The keys
  must not use the `metadata.` prefix, which RobotVision fuses across corrections.
- When several cameras update one object in the same chunk, the position is fused but
  `frame` refers to one of them (last camera in the batch for an existing track, first
  for a new one).
- `frame.timestamp` can differ from the message `timestamp`: the message time and the
  filtered position use the newest batch in the chunk.
- Analytics and events pass object data through, so events get `frame` without extra
  logic.
- The field is optional; existing consumers are not affected.
- The scene and event `timestamp` keep their meaning and are not used for frame lookup.
- The controller must not rewrite detection time (`rewrite_all_time` and
  `rewrite_bad_time` disabled) when export is used. The Tracker service does not
  rewrite detection time.

To get the video for an object or event:

1. Map `frame.camera_id` to the Stream Manager stream with the same `sensor_id`.
2. Retrieve the frame with `GET /v1/retrieve/{rec}/frame?timestamp=<frame.timestamp>&match=nearest`.
3. Draw the object with `frame.bounding_box_px`.

All exported streams share UTC, so frames from other cameras can be retrieved for the
same time with `match=nearest`. The controller also provides projected bounds for them
in `camera_bounds`; the Tracker service does not.

The lookup is the same in both timestamp modes. In `generated` mode the time is the
decode time, so the frame is exact within the exported stream.

## Alternatives Considered

- **Stream Manager connects directly to cameras**: simplest, but works only for NTP
  cameras without credentials. Allowed where possible; not the general solution.
- **DLSPS RTSP output**: no new code, but sender reports carry send time. Would need a
  change in DLSPS.
- **RTP header extension `rtphdrextntp64`**: carries frame time per packet, but Stream
  Manager reads only RTCP sender reports.
- **Switch modes at runtime (fallback)**: causes a time jump that fails the stream in
  Stream Manager.
- **Encode in both modes**: one export path, but wastes CPU/GPU and quality for NTP
  cameras whose video can be forwarded.
- **Forward without encode in `generated` mode, with a PTS-to-time map**: no encode
  cost, but the compressed branch must hold frames until the decoded branch reports
  their time, which couples the two branches and adds latency.
- **Assign host time right after `rtspsrc` in `generated` mode**: both modes forward
  without encode and the time is closer to capture, but it moves time assignment out of
  `sscape_timestamp_capture`, and it is not verified that the reference meta passes
  through `decodebin`. Can be revisited if encode cost becomes a problem.
- **Forward video in both modes**: not possible for sources that are not H.264/H.265
  over RTSP (for example USB or MJPEG); they must be encoded anyway.
- **Use the scene or event `timestamp` for frame lookup**: no schema change, but one
  message mixes detections from several cameras and times, and the position is
  filtered, so the frame cannot be identified.
- **List all contributing detections per object**: more complete, but the controller
  keeps only the last detection; one reference is enough to retrieve the video.
- **Track measurement provenance inside RobotVision**: exact per-camera association,
  but changes the MOT library; existing attribute propagation is sufficient.

## Consequences

### Positive

- One simple rule per camera; existing pipelines without export are unchanged.
- Reuses existing `rtspsrc` NTP support and `sscape_timestamp_capture`.
- No changes to DLSPS, DL Streamer, or Stream Manager.
- Any object or event can be linked to a video frame with one lookup.

### Negative

- Scenescape maintains its own RTSP export element.
- The object schema, controller, and Tracker service change to add `frame`.
- Cameras without NTP get the decode time, not the capture time. Time difference between decode time and capture time is marginal.
- Encoding exported streams costs CPU/GPU per camera.
- Not yet verified: `vah264enc`, long runs (clock drift and steps), and end-to-end with
  Stream Manager reaching `ntp_synced`.

## References

- [Stream Manager](https://github.com/open-edge-platform/edge-ai-libraries/tree/main/microservices/stream-manager)
- [DLSPS user scripts](../../dlstreamer-pipeline-server/README.md)
