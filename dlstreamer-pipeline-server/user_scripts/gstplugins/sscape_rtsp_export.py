# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""
Scenescape custom GStreamer sink that re-exports decoded frames as an H.264
RTSP stream at rtsp://<host>:<port>/<camera-id>. RTCP sender reports carry the
frame time assigned by `sscape_timestamp_capture` (the value published over
MQTT), so Stream Manager can retrieve the exact frame behind a detection.
"""

import json
import re
import threading
import time
from datetime import datetime, timedelta, timezone

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstBase", "1.0")
gi.require_version("GstRtspServer", "1.0")
from gi.repository import (  # pylint: disable=no-name-in-module
  GLib,
  GObject,
  Gst,
  GstBase,
  GstRtspServer,
)

from gstgva.video_frame import VideoFrame

from sscape_gst_log import GstCategoryLogger  # noqa: E402  pylint: disable=wrong-import-position


CAMERA_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
FRAME_TIME_CAPS = Gst.Caps.from_string("timestamp/x-unix")
FRAME_TIME_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
DEFAULT_PORT = 8555
DEFAULT_FPS = 15

# TODO: cameras with NTP (use-frame-ntp-timestamp) could forward compressed video without re-encode.
MEDIA_LAUNCH = (
  "( appsrc name=src is-live=true format=time do-timestamp=true max-buffers=5 leaky-type=downstream"
  " ! videoconvert ! openh264enc name=enc complexity=low rate-control=bitrate bitrate=2000000"
  " ! h264parse config-interval=-1 ! rtph264pay name=pay0 pt=96 )"
)

_GST_LOG = GstCategoryLogger(
  "sscape_rtsp_export",
  "Scenescape RTSP export element",
)

_servers = {}
_servers_lock = threading.Lock()


def _get_server(port: int) -> GstRtspServer.RTSPServer:
  """Return the RTSP server shared by all export elements on `port`."""
  with _servers_lock:
    server = _servers.get(port)
    if server is None:
      context = GLib.MainContext.new()
      server = GstRtspServer.RTSPServer()
      server.set_service(str(port))
      if server.attach(context) == 0:
        raise RuntimeError(f"cannot listen on RTSP port {port}")
      loop = GLib.MainLoop.new(context, False)
      threading.Thread(target=loop.run, name=f"rtsp-export-{port}", daemon=True).start()
      _servers[port] = server
    return server


class _ExportMedia(GstRtspServer.RTSPMedia):
  def do_setup_rtpbin(self, rtpbin):  # pylint: disable=arguments-differ
    # Sender reports map RTP time from buffer running time, not send time.
    rtpbin.set_property("rtcp-sync-send-time", False)
    return True


class _PtsRewriter:
  """Shift PTS so its running time maps to the frame time, snapped to a fixed-rate UTC grid.

  Stream Manager's FFmpeg guesses the frame rate from RTP timestamps and checks that
  last frame PTS + frame duration equals the next keyframe PTS (within 5 ms), so frame
  times are rounded to the nearest grid slot and keyframes follow the previous frame by
  exactly one slot.
  """

  def __init__(self, frame_duration):
    self._frame_duration = frame_duration
    self._origin = None
    self._last_slot = None

  def __call__(self, pad, info):
    buf = info.get_buffer()
    meta = buf.get_reference_timestamp_meta(FRAME_TIME_CAPS)
    element = pad.get_parent_element()
    clock = element.get_clock()
    segment_event = pad.get_sticky_event(Gst.EventType.SEGMENT, 0)
    if meta is None or clock is None or segment_event is None or buf.pts == Gst.CLOCK_TIME_NONE:
      return Gst.PadProbeReturn.DROP
    if self._origin is None:
      self._origin = meta.timestamp
    slot = round((meta.timestamp - self._origin) / self._frame_duration)
    if self._last_slot is not None:
      if buf.has_flags(Gst.BufferFlags.DELTA_UNIT):
        slot = max(slot, self._last_slot + 1)
      else:
        slot = self._last_slot + 1
    running_now = clock.get_time() - element.get_base_time()
    running_pts = segment_event.parse_segment().to_running_time(Gst.Format.TIME, buf.pts)
    frame_age = self._origin + slot * self._frame_duration - time.time_ns()
    new_pts = buf.pts + frame_age - (running_pts - running_now)
    if new_pts < 0:
      return Gst.PadProbeReturn.DROP
    self._last_slot = slot
    with info.writable_object() as writable:
      writable.pts = new_pts
      writable.dts = Gst.CLOCK_TIME_NONE
    return Gst.PadProbeReturn.OK


class RtspExport(GstBase.BaseSink):
  """Serve incoming raw video over RTSP with frame-time RTCP sender reports."""

  __gstmetadata__ = (
    "Scenescape RTSP Export",
    "Sink/Network/Video",
    "Encode frames to H.264 and serve over RTSP with frame time in RTCP SR",
    "Intel Scenescape",
  )

  __gsttemplates__ = (
    Gst.PadTemplate.new(
      "sink", Gst.PadDirection.SINK, Gst.PadPresence.ALWAYS,
      Gst.Caps.from_string("video/x-raw"),
    ),
  )

  __gproperties__ = {
    "camera-id": (
      str,
      "Camera ID",
      "RTSP mount path and Stream Manager sensor_id.",
      None,
      GObject.ParamFlags.READWRITE,
    ),
    "port": (
      int,
      "RTSP port",
      "RTSP server port, shared by all export elements in the process.",
      1, 65535, DEFAULT_PORT,
      GObject.ParamFlags.READWRITE,
    ),
  }

  def __init__(self):
    super().__init__()
    self.set_sync(False)
    self._log = _GST_LOG
    self._camera_id = None
    self._port = DEFAULT_PORT
    self._caps = None
    self._mounts = None
    self._appsrc = None
    self._lock = threading.Lock()

  def do_get_property(self, prop):  # pylint: disable=arguments-differ
    if prop.name == "camera-id":
      return self._camera_id
    if prop.name == "port":
      return self._port
    raise AttributeError(f"Unknown property {prop.name}")

  def do_set_property(self, prop, value):  # pylint: disable=arguments-differ
    if prop.name == "camera-id":
      self._camera_id = value or None
    elif prop.name == "port":
      self._port = int(value)
    else:
      raise AttributeError(f"Unknown property {prop.name}")

  def do_start(self):  # pylint: disable=arguments-differ
    if not self._camera_id or not CAMERA_ID_RE.match(self._camera_id):
      self._log.error(f"Invalid camera-id {self._camera_id!r}")
      return False
    try:
      server = _get_server(self._port)
    except RuntimeError as exc:
      self._log.error(str(exc))
      return False
    factory = GstRtspServer.RTSPMediaFactory()
    factory.set_launch(MEDIA_LAUNCH)
    factory.set_shared(True)
    factory.set_media_gtype(_ExportMedia.__gtype__)
    factory.connect("media-configure", self._on_media_configure)
    self._mounts = server.get_mount_points()
    self._mounts.add_factory(f"/{self._camera_id}", factory)
    self._log.info(f"RTSP export on rtsp://<host>:{self._port}/{self._camera_id}")
    return True

  def do_stop(self):  # pylint: disable=arguments-differ
    if self._mounts is not None:
      self._mounts.remove_factory(f"/{self._camera_id}")
      self._mounts = None
    with self._lock:
      self._appsrc = None
    return True

  def do_set_caps(self, caps):  # pylint: disable=arguments-differ
    with self._lock:
      self._caps = caps
      if self._appsrc is not None:
        self._appsrc.set_property("caps", caps)
    return True

  def do_render(self, buffer):  # pylint: disable=arguments-differ
    with self._lock:
      appsrc = self._appsrc
    if appsrc is None:
      return Gst.FlowReturn.OK
    frame_time = self._frame_time_ns(buffer)
    if frame_time is None:
      self._log.debug("No postdecode_timestamp on buffer; frame not exported")
      return Gst.FlowReturn.OK
    out = buffer.copy()
    out.make_writable()
    out.pts = Gst.CLOCK_TIME_NONE
    out.dts = Gst.CLOCK_TIME_NONE
    out.add_reference_timestamp_meta(FRAME_TIME_CAPS, frame_time, Gst.CLOCK_TIME_NONE)
    appsrc.emit("push-buffer", out)
    return Gst.FlowReturn.OK

  def _frame_time_ns(self, buffer):
    """Return the `sscape_timestamp_capture` frame time in Unix ns, or None."""
    for msg in VideoFrame(buffer, caps=self._caps).messages():
      try:
        stamp = json.loads(msg).get("postdecode_timestamp")
      except (ValueError, AttributeError):
        continue
      if stamp:
        utc = datetime.strptime(stamp, FRAME_TIME_FORMAT).replace(tzinfo=timezone.utc)
        return (utc - EPOCH) // timedelta(microseconds=1) * 1000
    return None

  def _on_media_configure(self, _factory, media):
    pipeline = media.get_element()
    appsrc = pipeline.get_by_name("src")
    ok, fps_n, fps_d = (False, 0, 1)
    with self._lock:
      if self._caps is not None:
        appsrc.set_property("caps", self._caps)
        ok, fps_n, fps_d = self._caps.get_structure(0).get_fraction("framerate")
    if not ok or fps_n <= 0:
      fps_n, fps_d = DEFAULT_FPS, 1
    pipeline.get_by_name("enc").set_property("gop-size", max(round(fps_n / fps_d), 1))
    pay_sink = pipeline.get_by_name("pay0").get_static_pad("sink")
    pay_sink.add_probe(Gst.PadProbeType.BUFFER, _PtsRewriter(Gst.SECOND * fps_d // fps_n))
    media.connect("unprepared", self._on_media_unprepared)
    with self._lock:
      self._appsrc = appsrc

  def _on_media_unprepared(self, _media):
    with self._lock:
      self._appsrc = None


GObject.type_register(RtspExport)
__gstelementfactory__ = (
  "sscape_rtsp_export",
  Gst.Rank.NONE,
  RtspExport,
)
