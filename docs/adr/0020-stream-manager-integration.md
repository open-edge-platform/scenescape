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

### Correlation TODO:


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
