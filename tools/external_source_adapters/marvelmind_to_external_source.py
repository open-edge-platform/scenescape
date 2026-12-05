# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Marvelmind (Dashboard MQTT output) → Scenescape external_source MQTT adapter.

Subscribes to the plain MQTT broker that the Marvelmind Dashboard publishes to,
and republishes each mobile-beacon (hedgehog) location as an authenticated
external_source message on scenescape/external/{publisher_id}/{thing_type},
where publisher_id is SCENESCAPE_SOURCE_ID.

Contract fields and examples:
  docs/user-guide/microservices/controller/data_formats.md
  (External Source Input Message Format)

How-to:
  docs/user-guide/how-to-guides/publish-external-source-adapter.md

The whole Marvelmind installation is one external source: the static
Marvelmind-to-scene calibration is sent as a reference_frame "scene" pose and
each hedgehog is an untracked object (track=false) at its raw Marvelmind
coordinates; the Scene Controller applies the transform. Scene-frame poses are
privileged, so the source_id must be listed in
CONTROLLER_TRUSTED_POSITIONING_SOURCES and bound with
CONTROLLER_EXTERNAL_SOURCE_BINDINGS. This is unrelated to the Positioning
microservice (positioning/), which resolves PTZ camera poses.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import sys
import time
from dataclasses import dataclass
from typing import Optional

from scene_common.mqtt import PubSub
from scene_common.timestamp import get_iso_time

logger = logging.getLogger(__name__)

IDENTITY_QUAT = [0.0, 0.0, 0.0, 1.0]
# Scene-data schema (analytics → UI regulated topic) requires a numeric [L,W,H]
# array; external_source allows omitting size, but null fails validation downstream.
DEFAULT_OBJECT_SIZE = [0.5, 0.5, 0.5]

# Dashboard MQTT payload field names vary between Dashboard versions, so lookups
# are case-insensitive and accept a few common spellings.
ADDRESS_KEYS = ("address", "addr", "hedge_address", "device_address", "hedge")
QUALITY_KEYS = ("quality", "q")
NESTED_LOCATION_KEYS = ("location", "position", "pos")
METRE_SUFFIXES = (("_m", 1.0), ("_mm", 0.001))
UNPARSED_PAYLOAD_LOG_CHARS = 200


@dataclass
class HedgeSample:
  """One hedgehog location reported by Marvelmind (metres, Marvelmind frame)."""

  address: str
  position: list
  quality: Optional[float] = None


def _env(name, default=None, required=False):
  value = os.environ.get(name, default)
  if required and (value is None or value == ""):
    raise SystemExit(f"Missing required environment variable: {name}")
  return value


def _parse_floats(name, raw, count):
  try:
    values = [float(x.strip()) for x in raw.split(",")]
  except ValueError as e:
    raise SystemExit(f"{name} must be {count} comma-separated numbers (got {raw!r})") from e
  if len(values) != count or not all(math.isfinite(v) for v in values):
    raise SystemExit(f"{name} must be {count} comma-separated finite numbers (got {raw!r})")
  return values


def _parse_size_env(name, default):
  raw = _env(name, default="")
  if not raw:
    return list(default)
  parts = _parse_floats(name, raw, 3)
  if not all(v > 0 for v in parts):
    raise SystemExit(f"{name} values must be > 0 (got {parts!r})")
  return parts


def _wait_mqtt_connected(pubsub, timeout_s=15):
  """Block until the MQTT client is connected or timeout."""
  deadline = time.monotonic() + timeout_s
  while time.monotonic() < deadline:
    if pubsub.isConnected():
      return True
    time.sleep(0.1)
  return False


def yaw_deg_to_quaternion(yaw_deg):
  """Rotation about the scene Z axis (degrees, counter-clockwise) as (x, y, z, w)."""
  half = math.radians(yaw_deg) * 0.5
  return [0.0, 0.0, math.sin(half), math.cos(half)]


def parse_scene_transform(raw):
  """Parse 'tx,ty,tz,yaw_deg' (Marvelmind origin in the scene) into a pose.

  Returns (translation, rotation quaternion); empty input means identity.
  """
  if not raw:
    return [0.0, 0.0, 0.0], list(IDENTITY_QUAT)
  tx, ty, tz, yaw_deg = _parse_floats("MARVELMIND_SCENE_TRANSFORM", raw, 4)
  return [tx, ty, tz], yaw_deg_to_quaternion(yaw_deg)


def _finite_number(value):
  if isinstance(value, bool) or not isinstance(value, (int, float)):
    return None
  return float(value) if math.isfinite(value) else None


def _lower_keys(payload):
  return {str(key).lower(): value for key, value in payload.items()}


def _flatten(payload):
  """Lower-case keys and merge one level of nested location objects."""
  if not isinstance(payload, dict):
    return None
  flat = _lower_keys(payload)
  for key in NESTED_LOCATION_KEYS:
    nested = flat.get(key)
    if isinstance(nested, dict):
      flat.update(_lower_keys(nested))
  return flat


def _axis(flat, axis, plain_scale):
  """Return one coordinate in metres from 'x', 'x_m' or 'x_mm' style keys."""
  for suffix, scale in (("", plain_scale),) + METRE_SUFFIXES:
    value = _finite_number(flat.get(axis + suffix))
    if value is not None:
      return value * scale
  return None


def _address(flat, topic):
  for key in ADDRESS_KEYS:
    value = flat.get(key)
    if isinstance(value, (int, str)) and not isinstance(value, bool) and str(value).strip():
      return str(value).strip()
  for segment in reversed(topic.split("/")):
    if segment.isdigit():
      return segment
  return None


def parse_location(topic, raw, plain_scale=1.0):
  """Parse one Dashboard MQTT message into a HedgeSample, or None if not a location.

  The hedgehog address comes from the payload or, failing that, from the last
  numeric topic segment. A missing z is treated as 0.
  """
  try:
    flat = _flatten(json.loads(raw))
  except ValueError:
    return None
  if flat is None:
    return None
  x = _axis(flat, "x", plain_scale)
  y = _axis(flat, "y", plain_scale)
  address = _address(flat, topic)
  if x is None or y is None or address is None:
    return None
  z = _axis(flat, "z", plain_scale)
  quality = next(
    (q for q in (_finite_number(flat.get(key)) for key in QUALITY_KEYS) if q is not None), None)
  return HedgeSample(address, [x, y, 0.0 if z is None else z], quality)


def object_id(source_id, address):
  """Persistent per-hedgehog object id, unique across Marvelmind installations."""
  return f"{source_id}-{address}"


def build_payload(sample, source_id, category, scene_transform, object_size,
                  fixed_z=None, timestamp=None):
  """Build an external_source dict for one hedgehog sample.

  See data_formats.md for required fields; do not invent alternate shapes.
  """
  translation, rotation = scene_transform
  position = list(sample.position)
  if fixed_z is not None:
    position[2] = fixed_z
  obj = {
    "id": object_id(source_id, sample.address),
    "category": category,
    "translation": position,
    "size": list(object_size),
  }
  # Marvelmind reports quality in percent; confidence must be > 0.
  if sample.quality is not None and sample.quality > 0:
    obj["confidence"] = min(sample.quality, 100.0) / 100.0
  return {
    "timestamp": timestamp or get_iso_time(),
    "source_id": source_id,
    "track": False,
    "pose": {
      "reference_frame": "scene",
      "translation": list(translation),
      "rotation": list(rotation),
      "provider": "marvelmind",
    },
    "objects": [obj],
  }


class MarvelmindBridge:
  """Converts Dashboard MQTT messages into external_source publishes."""

  def __init__(self, output, output_topic, input_topic, source_id, category,
               scene_transform, object_size, fixed_z=None, min_quality=0.0,
               addresses=None, plain_scale=1.0):
    self.output = output
    self.output_topic = output_topic
    self.input_topic = input_topic
    self.source_id = source_id
    self.category = category
    self.scene_transform = scene_transform
    self.object_size = object_size
    self.fixed_z = fixed_z
    self.min_quality = min_quality
    self.addresses = set(addresses) if addresses else None
    self.plain_scale = plain_scale
    self.publish_count = 0
    self._unparsed_topics = set()

  def on_input_connect(self, client, userdata, flags, rc):
    if rc != 0:
      logger.error(f"Marvelmind MQTT broker refused connection (rc={rc})")
      return
    logger.info(f"Subscribed to Marvelmind topic {self.input_topic}")
    client.subscribe(self.input_topic)

  def accepts(self, sample):
    if self.addresses is not None and sample.address not in self.addresses:
      return False
    if sample.quality is not None and sample.quality < self.min_quality:
      return False
    return True

  def handle_message(self, client, userdata, msg):
    sample = parse_location(msg.topic, msg.payload, self.plain_scale)
    if sample is None:
      self._log_unparsed(msg)
      return
    if not self.accepts(sample):
      logger.debug(f"Skipping hedgehog {sample.address} quality={sample.quality}")
      return
    payload = build_payload(
      sample, self.source_id, self.category, self.scene_transform,
      self.object_size, fixed_z=self.fixed_z)
    self.output.publish(self.output_topic, json.dumps(payload))
    self.publish_count += 1
    if self.publish_count == 1 or self.publish_count % 100 == 0:
      logger.info(
        f"Published #{self.publish_count} hedgehog={sample.address} "
        f"marvelmind_xyz={sample.position} quality={sample.quality}")

  def _log_unparsed(self, msg):
    if msg.topic in self._unparsed_topics:
      return
    self._unparsed_topics.add(msg.topic)
    raw = msg.payload[:UNPARSED_PAYLOAD_LOG_CHARS]
    logger.warning(f"Ignoring non-location messages on {msg.topic}, first payload: {raw!r}")


def _optional_float(raw):
  return float(raw) if raw not in (None, "") else None


def parse_args(argv=None):
  parser = argparse.ArgumentParser(
    description="Republish Marvelmind Dashboard MQTT locations as Scenescape "
                "external_source messages.")
  parser.add_argument(
    "--input-broker", default=_env("MARVELMIND_BROKER", "localhost"),
    help="Broker the Marvelmind Dashboard publishes to (MARVELMIND_BROKER)")
  parser.add_argument(
    "--input-port", type=int, default=int(_env("MARVELMIND_BROKER_PORT", "1883")),
    help="Port of the Marvelmind broker (MARVELMIND_BROKER_PORT)")
  parser.add_argument(
    "--input-topic", default=_env("MARVELMIND_TOPIC", "marvelmind/#"),
    help="Subscription matching the Dashboard 'Topic folder' (MARVELMIND_TOPIC)")
  parser.add_argument(
    "--scene-transform", default=_env("MARVELMIND_SCENE_TRANSFORM", ""),
    help="Marvelmind origin in the scene as 'tx,ty,tz,yaw_deg' (default: identity)")
  parser.add_argument(
    "--fixed-z", type=float, default=_optional_float(_env("MARVELMIND_FIXED_Z")),
    help="Replace the Marvelmind z (metres) before the scene transform, e.g. 0 for floor tracks")
  parser.add_argument(
    "--min-quality", type=float, default=float(_env("MARVELMIND_MIN_QUALITY", "0")),
    help="Drop samples whose reported quality (percent) is below this value")
  parser.add_argument(
    "--addresses", default=_env("MARVELMIND_ADDRESSES", ""),
    help="Comma-separated hedgehog addresses to publish (default: all)")
  parser.add_argument(
    "--position-scale", type=float, default=float(_env("MARVELMIND_POSITION_SCALE", "1.0")),
    help="Metres per unit for unsuffixed x/y/z fields (0.001 if the Dashboard sends mm)")
  return parser.parse_args(argv)


def _connect_output():
  broker = _env("SCENESCAPE_BROKER", "localhost")
  broker_port = int(_env("SCENESCAPE_BROKER_PORT", "1883"))
  mqtt_auth = _env("SCENESCAPE_MQTT_AUTH", required=True)
  root_cert = _env("SCENESCAPE_ROOT_CERT", required=True)
  mqtt_insecure = _env("SCENESCAPE_MQTT_INSECURE", "").lower() in ("1", "true", "yes")
  output = PubSub(mqtt_auth, None, root_cert, broker, port=broker_port,
                  insecure=mqtt_insecure)
  output.connect()
  output.loopStart()
  if not _wait_mqtt_connected(output, timeout_s=15):
    raise SystemExit(
      f"Scenescape MQTT broker {broker}:{broker_port} did not connect — ensure the "
      "broker port is published (tools/px4_sih_demo/compose.broker-port.yml)")
  return output


def _build_bridge(args, output):
  source_id = _env("SCENESCAPE_SOURCE_ID", required=True)
  thing_type = _env("SCENESCAPE_THING_TYPE", "person")
  if args.position_scale <= 0:
    raise SystemExit("--position-scale must be > 0")
  output_topic = PubSub.formatTopic(
    PubSub.DATA_EXTERNAL, scene_id=source_id, thing_type=thing_type)
  logger.info(f"Publishing to MQTT topic {output_topic} (publisher id={source_id})")
  addresses = [a.strip() for a in args.addresses.split(",") if a.strip()]
  return MarvelmindBridge(
    output, output_topic, args.input_topic, source_id,
    category=_env("SCENESCAPE_OBJECT_CATEGORY", thing_type),
    scene_transform=parse_scene_transform(args.scene_transform),
    object_size=_parse_size_env("SCENESCAPE_OBJECT_SIZE", DEFAULT_OBJECT_SIZE),
    fixed_z=args.fixed_z, min_quality=args.min_quality,
    addresses=addresses, plain_scale=args.position_scale)


def main(argv=None):
  logging.basicConfig(
    level=getattr(logging, _env("LOG_LEVEL", "INFO").upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s")

  args = parse_args(argv)
  output = _connect_output()
  bridge = _build_bridge(args, output)

  marvelmind = PubSub(_env("MARVELMIND_MQTT_AUTH") or None, None, None,
                      args.input_broker, port=args.input_port)
  marvelmind.onConnect = bridge.on_input_connect
  marvelmind.onMessage = bridge.handle_message
  try:
    marvelmind.connect()
  except OSError as e:
    raise SystemExit(
      f"Cannot reach Marvelmind MQTT broker {args.input_broker}:{args.input_port}: {e}") from e

  try:
    marvelmind.loopForever()
  except KeyboardInterrupt:
    logger.info("Interrupted; exiting")
  finally:
    marvelmind.disconnect()
    output.loopStop()
  return 0


if __name__ == "__main__":
  sys.exit(main())
