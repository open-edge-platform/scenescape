# SPDX-FileCopyrightText: (C) 2021 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from collections import defaultdict
from copy import deepcopy
import math
import os
import queue
import threading
import time
from types import SimpleNamespace

import ntplib
import orjson

from scene_common.cache_manager import CacheManager
from scene_common.transform import CameraPose
from controller.child_scene_controller import ChildSceneController
from scene_common.detections_builder import buildDetectionsList
from controller.external_source import ExternalSourcePoseCache, IdentityClaimRegistry
from controller.ilabs_tracking import (normalize_association_config, normalize_filter_config,
                                       warn_association_config)
from controller.scene import Scene, stripReidProvenance
from scene_common import log
from scene_common.geometry import Point, Region, Tripwire
from scene_common.mqtt import PubSub
from scene_common.positioning_dwell import seconds_to_ns
from scene_common.schema import SchemaValidation
from scene_common.timestamp import adjust_time, get_epoch_time, get_iso_time
from scene_common.transform import applyChildTransform
from controller.observability import metrics
from controller.ptz import provider as ptz_provider
from controller.ptz.ingress import PTZIngress
from controller.ptz.registry import PTZPoseRegistry
from controller.ptz.shadow import ShadowRecorder, SummaryRecorder
from controller.reid_env import (
  get_reid_client_cert,
  get_reid_client_key,
  get_reid_use_tls,
)
from controller.time_chunking import (DEFAULT_CHUNKING_RATE_FPS,
                                      MINIMAL_CHUNKING_RATE_FPS,
                                      MAXIMAL_CHUNKING_RATE_FPS)
from controller.tracking import EFFECTIVE_OBJECT_UPDATE_RATE, DEFAULT_SUSPENDED_TRACK_TIMEOUT_SECS
TRUSTED_POSITIONING_SOURCES_ENV_VAR = 'CONTROLLER_TRUSTED_POSITIONING_SOURCES'
EXTERNAL_SOURCE_BINDINGS_ENV_VAR = 'CONTROLLER_EXTERNAL_SOURCE_BINDINGS'
CONTROLLER_REID_MODE_ENV_VAR = 'CONTROLLER_REID_MODE'
REID_OWNERSHIP_SNAPSHOT_MAX_AGE_SECS = 30.0
# Ingest-failure errors are logged at most once per window for each publisher.
FAILURE_RATE_LIMIT_WINDOW_S = 10


class RateLimiter:
  """Allows an action at most once per window for each key."""

  def __init__(self, window_s, max_keys=1024):
    self._window_s = window_s
    self._max_keys = max_keys
    # key -> [last allowed time, calls suppressed since then]
    self._entries = {}

  def allow(self, key=None):
    """Return (allowed, suppressed), where suppressed is the number of calls
    blocked for this key since it was last allowed."""
    now = time.monotonic()
    entry = self._entries.get(key)
    if entry is not None:
      if now - entry[0] < self._window_s:
        entry[1] += 1
        return False, 0
      suppressed = entry[1]
      entry[0], entry[1] = now, 0
      return True, suppressed
    if len(self._entries) >= self._max_keys:
      # Keys come from untrusted topics: bound the table by dropping expired
      # entries only, and reject new keys while every cooldown is still active.
      self._entries = {k: e for k, e in self._entries.items()
                       if now - e[0] < self._window_s}
      if len(self._entries) >= self._max_keys:
        return False, 0
    self._entries[key] = [now, 0]
    return True, 0


def _parseAssociationConfig(tracker_config):
  """Normalized ``association`` block of a tracker config; the default block when it is malformed.

  An unknown ``method`` or a block that is not an object drops the whole block: its other fields were meant for
  another method.
  """
  association = tracker_config.get("association", {})
  if not isinstance(association, dict):
    log.error(f"Invalid association config in tracker config file: expected an object, got {association!r}; "
              "using the default association")
    return normalize_association_config()
  try:
    association_config = normalize_association_config(association)
  except ValueError as err:
    log.error(f"Invalid association config in tracker config file: {err}; using the default association")
    return normalize_association_config()
  warn_association_config(association_config)
  return association_config


def _parseFilterConfig(tracker_config):
  """Normalized top-level ``filter`` block (q, r, P0) of a tracker config; the production constants when it is absent.

  Each invalid field is logged and takes its own default; a block that is not an object takes all defaults.
  """
  return normalize_filter_config(tracker_config.get("filter"))


def _parseTrustedSources(value):
  """Parse a comma-separated list of source IDs authorized to publish poses
  already expressed in scene-local coordinates. Fails closed: an unset or
  empty value trusts no source."""
  if not value:
    return frozenset()
  return frozenset(item.strip() for item in value.split(',') if item.strip())

def _parseExternalSourceBindings(value):
  """Parse manual publisher→scene bindings.

  Format: ``publisher_id:scene_uid,publisher_id:scene_uid2,...``
  Returns a dict of publisher_id → frozenset(scene_uid). Empty/unset means
  no manual bindings (wgs84 publishers use geospatial auto-attach).
  """
  bindings = {}
  if not value:
    return bindings
  for item in value.split(','):
    item = item.strip()
    if not item:
      continue
    if ':' not in item:
      log.warning("Ignoring malformed %s entry (expected publisher:scene): %r",
                  EXTERNAL_SOURCE_BINDINGS_ENV_VAR, item)
      continue
    publisher_id, scene_uid = item.split(':', 1)
    publisher_id = publisher_id.strip()
    scene_uid = scene_uid.strip()
    if not publisher_id or not scene_uid:
      log.warning("Ignoring malformed %s entry: %r",
                  EXTERNAL_SOURCE_BINDINGS_ENV_VAR, item)
      continue
    bindings.setdefault(publisher_id, set()).add(scene_uid)
  return {publisher_id: frozenset(scenes) for publisher_id, scenes in bindings.items()}


class SceneController:

  def __init__(self, rewrite_bad_time, rewrite_all_time, max_lag, mqtt_broker,
               mqtt_auth, rest_url, rest_auth, client_cert, root_cert, ntp_server,
               tracker_config_file, schema_file, visibility_topic, data_source,
               reid_config_file=None, pose_adjustment_config_file=None, ptz_settings=None):
    self.cert = client_cert
    self.root_cert = root_cert
    self.rewrite_bad_time = rewrite_bad_time
    self.rewrite_all_time = rewrite_all_time
    self.max_lag = max_lag
    self.broker = mqtt_broker
    self.mqtt_auth = mqtt_auth
    self.tracker_config_data = {}
    self.tracker_config_file = tracker_config_file
    self.reid_config_data = {}
    self.reid_config_file = reid_config_file
    self.pose_adjustment_config_data = {}
    self.pose_adjustment_config_file = pose_adjustment_config_file

    if tracker_config_file is not None:
      self.extractTrackerConfigData(tracker_config_file)

    if reid_config_file is not None:
      self.extractReidConfigData(reid_config_file)

    self.reid_ownership_mode = os.getenv(CONTROLLER_REID_MODE_ENV_VAR, 'controller').strip().lower()
    if self.reid_ownership_mode not in ('controller', 'service'):
      raise ValueError(f"{CONTROLLER_REID_MODE_ENV_VAR} must be 'controller' or 'service'")
    self._reid_ownership_lock = threading.Lock()
    self._reid_ownership_snapshots = {}
    if self.reid_ownership_mode == 'service':
      self.reid_config_data['controller_reid_enabled'] = False
      log.info("ReID decisions and enrollment are owned by reid-service")

    if pose_adjustment_config_file is not None:
      self.extractPoseAdjustmentConfigData(pose_adjustment_config_file)

    self.last_time_sync = None
    self.ntp_server = ntp_server
    self.ntp_client = ntplib.NTPClient()
    self.time_offset = 0

    self.schema_val = SchemaValidation(schema_file, is_multi_message=True)

    self.ptz_settings = ptz_settings
    self.ptz_registry = None
    self.ptz_ingress = None
    if ptz_settings is not None:
      self.ptz_registry = PTZPoseRegistry(ptz_settings, self.schema_val, self._ptzClock)
      self.ptz_ingress = PTZIngress(ptz_settings, self.ptz_registry,
                                    self._ptzRecorder(ptz_settings))
      ptz_provider.set_active_registry(self.ptz_registry)
      log.info(f"PTZ pose consumption: {ptz_settings.mode.upper()} mode")

    self.pubsub = PubSub(mqtt_auth, client_cert, root_cert, mqtt_broker, keepalive=60)
    self.pubsub.onConnect = self.onConnect
    self.pubsub.connect()

    self.cache_manager = CacheManager(
      data_source,
      rest_url,
      rest_auth,
      root_cert,
      self.tracker_config_data,
      self.reid_config_data,
      self.pose_adjustment_config_data,
    )

    self.visibility_topic = visibility_topic
    log.info(f"Publishing camera visibility info on {self.visibility_topic} topic.")

    self.external_source_pose_cache = ExternalSourcePoseCache(
      sweep_grace_seconds=self.max_lag,
      sweep_time_provider=self._getExternalSourceSweepTime)
    self.identity_claim_registry = IdentityClaimRegistry(
      sweep_grace_seconds=self.max_lag,
      sweep_time_provider=self._getExternalSourceSweepTime)
    # Expired-entry cleanup runs on a background daemon timer rather than
    # inline on the MQTT message-handling thread, so a burst of accumulated
    # entries never stalls ingestion (see external_source.py).
    self.external_source_pose_cache.startBackgroundSweep()
    self.identity_claim_registry.startBackgroundSweep()
    self.trusted_positioning_sources = _parseTrustedSources(
      os.getenv(TRUSTED_POSITIONING_SOURCES_ENV_VAR))
    self.external_source_bindings = _parseExternalSourceBindings(
      os.getenv(EXTERNAL_SOURCE_BINDINGS_ENV_VAR))
    if self.external_source_bindings:
      log.info("Loaded %s manual external-source bindings for %s publishers",
               EXTERNAL_SOURCE_BINDINGS_ENV_VAR, len(self.external_source_bindings))
    self._failure_log_limiter = RateLimiter(FAILURE_RATE_LIMIT_WINDOW_S)
    self._moving_object_queue = queue.Queue(maxsize=1000)
    self._moving_object_stop = threading.Event()
    self._moving_object_worker = threading.Thread(
      target=self._processMovingObjectQueue,
      name="scene-moving-object-worker",
      daemon=True,
    )
    self._moving_object_worker.start()
    return

  def extractTrackerConfigData(self, tracker_config_file):
    if not os.path.exists(tracker_config_file) and not os.path.isabs(tracker_config_file):
      script = os.path.realpath(__file__)
      tracker_config_file = os.path.join(os.path.dirname(script), tracker_config_file)
    with open(tracker_config_file) as json_file:
      tracker_config = orjson.loads(json_file.read())
      self.tracker_config_data["max_unreliable_time"] = tracker_config["max_unreliable_time_s"]
      self.tracker_config_data["non_measurement_time_dynamic"] = tracker_config["non_measurement_time_dynamic_s"]
      self.tracker_config_data["non_measurement_time_static"] = tracker_config["non_measurement_time_static_s"]
      self.tracker_config_data["effective_object_update_rate"] = self._extractTrackerRate(tracker_config, "effective_object_update_rate", EFFECTIVE_OBJECT_UPDATE_RATE)
      self._extractTimeChunkingEnabled(tracker_config)
      self.tracker_config_data["time_chunking_rate_fps"] = self._extractTrackerRate(tracker_config, "time_chunking_rate_fps", DEFAULT_CHUNKING_RATE_FPS, MINIMAL_CHUNKING_RATE_FPS, MAXIMAL_CHUNKING_RATE_FPS)
      self.tracker_config_data["suspended_track_timeout_secs"] = tracker_config.get("suspended_track_timeout_secs", DEFAULT_SUSPENDED_TRACK_TIMEOUT_SECS)

      if "persist_attributes" in tracker_config:
        if isinstance(tracker_config["persist_attributes"], dict):
          self.tracker_config_data["persist_attributes"] = tracker_config["persist_attributes"]
        else:
          log.error("Invalid persist_attributes format in tracker config file")
          self.tracker_config_data["persist_attributes"] = {}

      self.tracker_config_data["association"] = _parseAssociationConfig(tracker_config)
      self.tracker_config_data["filter"] = _parseFilterConfig(tracker_config)
    return

  def extractReidConfigData(self, reid_config_file):
    """Extract REID configuration from reid-config.json file"""
    if not os.path.exists(reid_config_file) and not os.path.isabs(reid_config_file):
      script = os.path.realpath(__file__)
      reid_config_file = os.path.join(os.path.dirname(script), reid_config_file)
    with open(reid_config_file) as json_file:
      reid_config = orjson.loads(json_file.read())
      self.reid_config_data = reid_config
      log.info(f"Loaded REID configuration from {reid_config_file}: {self.reid_config_data}")
    return

  def extractPoseAdjustmentConfigData(self, pose_adjustment_config_file):
    """Extract pose adjustment routing configuration from pose-adjustment-route.json file"""
    if not os.path.exists(pose_adjustment_config_file) and not os.path.isabs(pose_adjustment_config_file):
      script = os.path.realpath(__file__)
      pose_adjustment_config_file = os.path.join(os.path.dirname(script), pose_adjustment_config_file)
    with open(pose_adjustment_config_file) as json_file:
      pose_adjustment_config = orjson.loads(json_file.read())
      self.pose_adjustment_config_data = pose_adjustment_config
      log.info(
        f"Loaded pose adjustment configuration from {pose_adjustment_config_file}: "
        f"{self.pose_adjustment_config_data}"
      )
    return

  def _extractTrackerRate(self, tracker_config, parameter_name, default_rate, min_rate=None, max_rate=None):
    """Extract and validate rate parameter from tracker config."""

    if parameter_name not in tracker_config:
      log.warning(f"{parameter_name} not specified in tracker configuration, will use default rate of {default_rate} fps.")
      return default_rate

    try:
      rate_fps = int(tracker_config[parameter_name])
      if rate_fps <= 0:
        raise ValueError(f"{parameter_name} must be a positive integer.")
      if min_rate is not None and rate_fps < min_rate:
        raise ValueError(f"{parameter_name} must be at least {min_rate}.")
      if max_rate is not None and rate_fps > max_rate:
        raise ValueError(f"{parameter_name} must be at most {max_rate}.")
      log.info(f"{parameter_name}: {rate_fps}")
      return rate_fps
    except (ValueError, TypeError) as e:
      raise ValueError(f"Invalid value for {parameter_name} in tracker configuration") from e

  def _extractTimeChunkingEnabled(self, tracker_config):
    """Extract and validate time_chunking_enabled flag"""
    if "time_chunking_enabled" not in tracker_config:
      log.warning("Time chunking enabled flag missing in tracker config file, enabling time chunking.")
      self.tracker_config_data["time_chunking_enabled"] = True
      return

    try:
      self.tracker_config_data["time_chunking_enabled"] = bool(tracker_config["time_chunking_enabled"])
      log.info(f"Time chunking enabled: {self.tracker_config_data['time_chunking_enabled']}")
    except (ValueError, TypeError):
      raise ValueError("Invalid value for time_chunking_enabled in tracker config file.")
    return

  def loopForever(self):
    return self.pubsub.loopForever()

  def _getExternalSourceSweepTime(self):
    """Return the NTP-corrected time used to accept external-source events."""
    return get_epoch_time() + self.time_offset

  @staticmethod
  def _ptzRecorder(ptz_settings):
    if ptz_settings.shadow_per_decision:
      return ShadowRecorder(ptz_settings.run_id, ptz_settings.shadow_sample_every_n)
    return SummaryRecorder()

  def _ptzClock(self):
    """Synchronized local time in ns and whether the clock is within the configured bound."""
    synchronized = (self.last_time_sync is not None
                    and abs(self.time_offset) <= self.ptz_settings.consumer.max_clock_offset_s)
    return seconds_to_ns(get_epoch_time() + self.time_offset), synchronized

  def _ptzFilter(self, scene, camera_id, jdata, msg_when):
    """Apply the PTZ dwell gate; returns (process, pose_context)."""
    if getattr(self, 'ptz_ingress', None) is None:
      return True, None
    return self.ptz_ingress.filter(scene, camera_id, jdata, msg_when)

  def handlePoseMessage(self, client, userdata, message):
    """PoseContext callback; runs on the MQTT thread and never blocks."""
    try:
      self.ptz_registry.on_pose_message(message.topic, message.payload)
    except Exception as e:
      log.error(f"Failed to process PoseContext on {message.topic}: {e}")
    return

  def handlePositioningStatusMessage(self, client, userdata, message):
    """Resolver status/LWT callback; runs on the MQTT thread and never blocks."""
    try:
      self.ptz_registry.on_status_message(message.topic, message.payload)
    except Exception as e:
      log.error(f"Failed to process positioning status on {message.topic}: {e}")
    return

  def _addPTZSubscriptions(self, need_subscribe):
    """Subscribe only to poses of this Controller's assigned PTZ cameras and their resolvers."""
    if getattr(self, 'ptz_registry', None) is None:
      return
    self.ptz_registry.reconcile(self.scenes)
    for source_id in self.ptz_registry.pose_source_ids():
      need_subscribe.add((
        PubSub.formatTopic(PubSub.POSITIONING_POSE, source_id=source_id),
        self.handlePoseMessage,
      ))
    for resolver_id in self.ptz_registry.resolver_ids():
      need_subscribe.add((
        PubSub.formatTopic(PubSub.POSITIONING_STATUS, resolver_id=resolver_id),
        self.handlePositioningStatusMessage,
      ))
    return

  def shutdown(self):
    """Stop background maintenance threads owned by this controller.

    Safe to call multiple times. The MQTT/tracker threads are not joined
    here since ``loopForever()`` normally only returns on process exit, at
    which point these daemon threads are torn down anyway; this exists for
    graceful cleanup paths (tests, future signal handling).
    """
    # Remote child loops are the only producers for this queue. Stop them
    # first so no message is accepted while the worker is being shut down.
    for child_obj in getattr(self, 'subscribed_children', {}).values():
      try:
        child_obj.client.disconnect()
      except Exception as e:
        log.warning(f"Failed to disconnect remote child {child_obj.child_id}: {e}")
      finally:
        child_obj.loopStop()

    self._moving_object_stop.set()
    if hasattr(self, '_moving_object_worker') and self._moving_object_worker.is_alive():
      self._moving_object_worker.join(timeout=5)

    self.external_source_pose_cache.stopBackgroundSweep()
    self.identity_claim_registry.stopBackgroundSweep()
    if getattr(self, 'ptz_registry', None) is not None \
        and ptz_provider.active_registry() is self.ptz_registry:
      ptz_provider.set_active_registry(None)
    return

  def publishDetections(self, scene, objects, ts, otype, jdata, camera_id):
    if not hasattr(scene, 'last_published_detection'):
      scene.last_published_detection = defaultdict(lambda: None)
    metric_attributes = {
      "camera": camera_id if camera_id is not None else "unknown",
      "category": otype,
      "scene": scene.name
    }
    metrics.record_object_count(len(objects), metric_attributes)

    if camera_id is not None:
      jdata['camera_id'] = camera_id

    self.publishSceneDetections(scene, objects, otype, jdata)
    return

  def shouldPublish(self, last, now, max_delay):
    return last is None or now - last >= max_delay

  def publishSceneDetections(self, scene, objects, otype, jdata):
    # Free-run unregulated output for analytics. Empty objects lists are
    # intentional: no detections is state. Rate limiting belongs only on
    # analytics' regulated topic.
    jdata['objects'] = buildDetectionsList(objects, scene, self.visibility_topic == 'unregulated', include_sensors=False)
    if 'debug_hmo_start_time' in jdata:
      jdata['debug_hmo_processing_time'] = get_epoch_time() - jdata['debug_hmo_start_time']
    # Convert numpy types to native Python types for JSON serialization
    jstr = orjson.dumps(jdata, option=orjson.OPT_SERIALIZE_NUMPY)
    new_topic = PubSub.formatTopic(PubSub.DATA_SCENE, scene_id=scene.uid,
                                   thing_type=otype)
    self.pubsub.publish(new_topic, jstr)
    self.publishExternalDetections(scene, otype, objects, jdata)
    return

  def publishExternalDetections(self, scene, otype, objects, jdata_base):
    # Hierarchy output onto scenescape/external/{scene_uid}/+. Parents that
    # care (local or remote via ChildSceneController) subscribe; this
    # instance drops its own no-parent echoes cheaply in
    # handleMovingObjectMessage before schema/NTP work.
    now = get_epoch_time()
    if self.shouldPublish(scene.last_published_detection[otype], now, 1/scene.external_update_rate):
      scene.last_published_detection[otype] = get_epoch_time()

      # Rebuild detections list with sensor data included
      ownership_snapshot = None
      if getattr(self, 'reid_ownership_mode', 'controller') == 'service':
        ownership_snapshot = self._serviceReidOwnershipSnapshot(scene.uid, otype)
        reid_policy = (ownership_snapshot['write_mode'] if ownership_snapshot is not None
                       else 'withhold')
      else:
        reid_policy = self._hierarchyReidPublishPolicy(scene, otype)
      will_enroll = reid_policy == 'will_enroll'
      jdata = jdata_base.copy()

      # Hierarchy output must not carry agent publisher fields. If source_id
      # leaks onto external/{scene_uid}/+, the wildcard subscription re-ingests
      # it and rejects the message (source_id != scene uid).
      jdata.pop('source_id', None)
      jdata.pop('pose', None)
      jdata.pop('track', None)

      reid_enrolled_fn = None
      if will_enroll:
        if ownership_snapshot is not None:
          reid_enrolled_fn = lambda aobj, _snapshot=ownership_snapshot: (
            self._serviceTrackHasReidEnrollment(_snapshot, aobj))
        else:
          reid_enrolled_fn = lambda aobj, _scene=scene: (
            self._trackHasReidEnrollment(_scene, aobj))

      jdata['objects'] = buildDetectionsList(
        objects, scene, self.visibility_topic == 'unregulated', include_sensors=True,
        attach_reid_provenance=True,
        minimum_bbox_area=scene.reid_config_data.get('minimum_bbox_area'),
        will_enroll_reid=will_enroll,
        withhold_reid=(reid_policy == 'withhold'),
        reid_enrolled_fn=reid_enrolled_fn)
      if ownership_snapshot is not None:
        self._applyServiceIdentitySnapshot(jdata['objects'], ownership_snapshot)
        jdata['unique_detection_count'] = ownership_snapshot.get(
          'unique_id_count', jdata.get('unique_detection_count', 0))
      jstr = orjson.dumps(jdata, option=orjson.OPT_SERIALIZE_NUMPY)

      scene_hierarchy_topic = PubSub.formatTopic(PubSub.DATA_EXTERNAL, scene_id=scene.uid,
                                                 thing_type=otype)
      self.pubsub.publish(scene_hierarchy_topic, jstr)
    return

  def handleReidOwnershipMessage(self, client, userdata, message):
    """Cache a validated, fresh service ownership snapshot by scene/category."""
    try:
      snapshot = orjson.loads(message.payload)
      scene_id = str(snapshot['scene_id'])
      category = str(snapshot['category'])
      timestamp = float(snapshot['timestamp'])
      write_mode = snapshot['write_mode']
      tracks = snapshot['tracks']
      unique_id_count = snapshot.get('unique_id_count')
      if (not scene_id or not category or not math.isfinite(timestamp) or write_mode not in
          ('passthrough', 'withhold', 'will_enroll') or not isinstance(tracks, dict)):
        raise ValueError("invalid ownership snapshot fields")
      if unique_id_count is not None and (
          isinstance(unique_id_count, bool) or not isinstance(unique_id_count, int)
          or unique_id_count < 0):
        raise ValueError("invalid ownership unique_id_count")
      if abs(time.time() - timestamp) > REID_OWNERSHIP_SNAPSHOT_MAX_AGE_SECS:
        return
      for track_id, track in tracks.items():
        if not isinstance(track_id, str) or not isinstance(track, dict) \
            or not isinstance(track.get('enrolled'), bool) \
            or track.get('gid') is not None and not isinstance(track.get('gid'), str) \
            or track.get('reid_state') not in (
              'pending_collection', 'matched', 'query_no_match', 'reid_disabled'):
          raise ValueError("invalid ownership track entry")
        similarity = track.get('similarity')
        if similarity is not None and (
            isinstance(similarity, bool) or not isinstance(similarity, (int, float))
            or not math.isfinite(similarity)):
          raise ValueError("invalid ownership similarity")
    except (KeyError, TypeError, ValueError, orjson.JSONDecodeError) as error:
      log.warning(f"Ignoring invalid ReID ownership snapshot: {error}")
      return
    with self._reid_ownership_lock:
      self._reid_ownership_snapshots[(scene_id, category)] = snapshot

  def _serviceReidOwnershipSnapshot(self, scene_id, category):
    with self._reid_ownership_lock:
      snapshot = self._reid_ownership_snapshots.get((str(scene_id), str(category)))
    if snapshot is None:
      return None
    if abs(time.time() - float(snapshot['timestamp'])) > REID_OWNERSHIP_SNAPSHOT_MAX_AGE_SECS:
      return None
    return snapshot

  @staticmethod
  def _serviceTrackHasReidEnrollment(snapshot, aobj):
    track_id = str(getattr(aobj, 'gid', ''))
    return bool(snapshot.get('tracks', {}).get(track_id, {}).get('enrolled', False))

  @staticmethod
  def _applyServiceIdentitySnapshot(objects, snapshot):
    """Apply service-owned identity state to serialized hierarchy detections."""
    tracks = snapshot.get('tracks', {})
    for detection in objects:
      track_id = str(detection.get('id', ''))
      track = tracks.get(track_id)
      if track is None:
        continue
      reid_state = track.get('reid_state')
      if reid_state is not None:
        detection['reid_state'] = reid_state
      if 'similarity' in track:
        detection['similarity'] = track['similarity']
      service_gid = track.get('gid')
      if service_gid is None or str(service_gid) == track_id:
        continue

      previous_ids = list(detection.get('previous_ids_chain') or [])
      if not any(str(entry.get('id')) == track_id for entry in previous_ids):
        previous_ids.append({
          'id': track_id,
          'timestamp': get_iso_time(float(snapshot['timestamp'])),
          'similarity_score': track.get('similarity'),
        })
      detection['previous_ids_chain'] = previous_ids
      detection['id'] = str(service_gid)

  def _sceneHasReidWriteIntent(self):
    """
    True when this controller is configured to own ReID database writes.

    TLS deployments mount client certs only on ReID-enabled compose profiles;
    parent-only / passthrough children keep the TLS default and omit those certs.
    Setting REID_USE_TLS=false is an explicit non-mTLS ReID choice and implies
    write intent even when hostname/database env vars use built-in defaults.
    """
    if get_reid_use_tls():
      return (os.path.exists(get_reid_client_cert())
              and os.path.exists(get_reid_client_key()))
    return True

  def _hierarchyReidPublishPolicy(self, scene, category):
    """
    Decide how hierarchy output should treat ReID embeddings for this scene.

    Returns one of:
      - 'will_enroll': write intent exists and at least one successful write was
        confirmed — enable per-track will_enroll/enrolled stamps so parents skip
        writes for tracks this child owns. Survives later write-health or
        reid_enabled clears so parents do not sole-enroll crops already stored.
      - 'withhold': ReID write intent exists but schema is not ready yet, or no
        successful write has been confirmed yet (and no empty-batch fallback) —
        do not forward *local* embeddings (avoids parent sole-enroll before the
        child can write, and avoids claiming will_enroll when the child cannot
        enroll). Inherited vetted embeddings still forward.
      - 'passthrough': no local ReID write path, writes are failing before the
        first confirm, or empty batches occurred before the first confirmed write
        — forward vetted crops without will_enroll so the parent may sole-enroll.
        Local enrollment also stops in those handoff modes so the child does not
        keep writing under passthrough.
    """
    category_tracker = getattr(getattr(scene, 'tracker', None), 'trackers', {}).get(category)
    uuid_manager = getattr(category_tracker, 'uuid_manager', None)
    if uuid_manager is None:
      return 'passthrough'
    if not self._sceneHasReidWriteIntent():
      return 'passthrough'
    # Confirmed writes keep will_enroll mode even if reid later disables or
    # write-health clears — per-track stamps limit claims to owned tracks.
    if getattr(uuid_manager, 'reid_write_confirmed', False):
      return 'will_enroll'
    if not getattr(uuid_manager, 'reid_enabled', False):
      return 'passthrough'
    if not getattr(uuid_manager, 'reid_write_healthy', True):
      return 'passthrough'
    if getattr(uuid_manager, 'reid_empty_batch_before_confirm', False):
      return 'passthrough'
    database = getattr(uuid_manager, 'reid_database', None)
    if getattr(database, '_schema_ready', False) is not True:
      return 'withhold'
    return 'withhold'

  def _trackHasReidEnrollment(self, scene, aobj):
    """True when this track owns or is accumulating a local ReID write."""
    category_tracker = getattr(getattr(scene, 'tracker', None), 'trackers', {}).get(aobj.category)
    uuid_manager = getattr(category_tracker, 'uuid_manager', None)
    if uuid_manager is None:
      return False
    rv_id = getattr(aobj, 'rv_id', None)
    if rv_id is None:
      return False
    entry = uuid_manager.features_for_database.get(rv_id)
    if entry and entry.get('reid_vectors'):
      return True
    if uuid_manager.enrollment_features.get(rv_id):
      return True
    if uuid_manager.local_enrollment_features.get(rv_id):
      return True
    if uuid_manager.quality_features.get(rv_id):
      return True
    if rv_id in uuid_manager.active_query:
      return True
    with uuid_manager.active_ids_lock:
      values = uuid_manager.active_ids.get(rv_id)
    return bool(values and values[0] is not None)

  # Message handling
  def handleMovingObjectMessage(self, client, userdata, message):
    """Queue every moving-object message for serialized processing.

    Both the parent MQTT loop and remote-child MQTT loops may receive object
    data. A single worker owns scene/tracker mutation and downstream publishes.
    """
    self.enqueueRemoteCallback(self._processMovingObjectMessage, message)
    return

  def enqueueRemoteCallback(self, callback, message):
    """Queue a remote MQTT callback with an immutable message snapshot."""
    queued_message = SimpleNamespace(
      topic=str(message.topic),
      payload=bytes(message.payload),
    )
    self._enqueueRemoteWork(callback, None, None, queued_message,
                            f"topic={queued_message.topic}")
    return

  def enqueueRemoteChildStatus(self, child_id, status):
    """Publish a remote-child status from the serialized remote work path."""
    self._enqueueRemoteWork(self._publishRemoteChildStatus, child_id, status,
                            f"child={child_id} status={status}")
    return

  def _publishRemoteChildStatus(self, child_id, status):
    topic = PubSub.formatTopic(PubSub.SYS_CHILDSCENE_STATUS, scene_id=child_id)
    self.pubsub.publish(topic, status)
    return

  def _enqueueRemoteWork(self, callback, *args):
    """Submit bounded remote-child work without blocking its MQTT loop."""
    description = args[-1]
    callback_args = args[:-1]
    if self._moving_object_stop.is_set():
      return
    try:
      self._moving_object_queue.put_nowait((callback, callback_args, description))
    except queue.Full:
      log.warning(f"Dropping remote-child work because processing queue is full: {description}")
    return

  def _processMovingObjectQueue(self):
    """Process queued remote-child data outside child MQTT loop threads."""
    while not self._moving_object_stop.is_set():
      try:
        callback, callback_args, description = self._moving_object_queue.get(timeout=0.5)
      except queue.Empty:
        continue

      try:
        callback(*callback_args)
      except Exception as e:
        log.error(
          f"Failed to process queued remote-child work ({description}): {e}"
        )
      finally:
        self._moving_object_queue.task_done()
    return

  def _isOwnHierarchyEcho(self, topic, jdata):
    if topic.get('_topic_id') != PubSub.DATA_EXTERNAL or 'source_id' in jdata:
      return False
    local = self.cache_manager.sceneWithID(topic['scene_id'])
    return local is not None and not getattr(local, 'parent', None)

  @staticmethod
  def _parseJSONObject(message):
    """Return the JSON object in an MQTT payload, or None (logged) if it is invalid."""
    try:
      jdata = orjson.loads(message.payload.decode('utf-8'))
    except (orjson.JSONDecodeError, UnicodeDecodeError) as e:
      log.error(f"Invalid JSON payload on {message.topic}: {e}")
      return None
    if not isinstance(jdata, dict):
      log.error(f"Malformed payload on {message.topic}: expected JSON object")
      return None
    return jdata

  def _processMovingObjectMessage(self, client, userdata, message):

    topic = PubSub.parseTopic(message.topic)
    jdata = self._parseJSONObject(message)
    if jdata is None:
      return

    # Own hierarchy echo: this instance published to external/{own_uid}/+
    # and the wildcard subscription delivered it back. A local scene with
    # no parent has no hierarchy consumer on this broker — drop before
    # schema validation, NTP sync, or child-object handling. Remote-child
    # payloads arrive on the parent via ChildSceneController; there
    # sceneWithID(child_uid) is None so this check does not fire.
    if self._isOwnHierarchyEcho(topic, jdata):
      return

    metric_attributes = {
        "topic": message.topic,
        "camera": jdata.get("id", "unknown"),
    }
    metrics.inc_messages(metric_attributes)
    with metrics.time_mqtt_handler(metric_attributes):
      if 'camera_id' in topic and not self.schema_val.validateMessage("detector", jdata):
        return

      if topic['_topic_id'] == PubSub.DATA_EXTERNAL and 'source_id' in jdata \
          and not self.schema_val.validateMessage("external_source", jdata):
        return

      now = get_epoch_time()
      self.time_offset, self.last_time_sync = adjust_time(now, self.ntp_server, self.ntp_client,
                                                      self.last_time_sync, self.time_offset,
                                                      ntplib.NTPException)
      now += self.time_offset
      if 'updatecamera' in jdata:
        return

      jdata['debug_hmo_start_time'] = now
      # MQTT optics (intrinsics/distortion/resolution) are applied ephemerally with
      # extrinsics in processCameraData → cameraSnapshot when unlocked. They are not
      # persisted to Manager. External-source messages still resolve via
      # ExternalSourcePoseCache (ADR 0016).

      if self.rewrite_all_time:
        msg_when = now
        jdata['timestamp'] = get_iso_time(now)
      else:
        msg_when = get_epoch_time(jdata['timestamp'])

      lag = abs(now - msg_when)
      if lag > self.max_lag:
        if not self.rewrite_bad_time:
          metric_attributes["reason"] = "fell_behind"
          metrics.inc_dropped(metric_attributes)
          log.warning("{} FELL BEHIND by {}. SKIPPING {}".format(
            message.topic, lag, jdata.get('id', jdata.get('source_id', 'unknown'))))
          return
        msg_when = now

      camera_id = None
      if topic['_topic_id'] == PubSub.DATA_EXTERNAL:
        detection_types = [topic['thing_type']]
        # Path segment is the publisher id (child scene uid or agent source_id).
        publisher_id = topic['scene_id']
        sender = self.cache_manager.sceneWithID(publisher_id)
        if 'source_id' in jdata and sender is None:
          if jdata['source_id'] != publisher_id:
            log.error("External source_id %r does not match topic publisher id %r",
                      jdata['source_id'], publisher_id)
            return
          scenes = self._scenesForExternalPublisher(publisher_id, jdata, msg_when)
          if not scenes:
            log.warning("No scene binding for external publisher %s", publisher_id)
            return
          detection_types = self._externalDetectionTypes(jdata, topic['thing_type'])
          for scene in scenes:
            jdata_scene = dict(jdata)
            jdata_scene['objects'] = [dict(obj) for obj in jdata.get('objects', [])]
            success = self._handleExternalSourceObject(
              scene, jdata_scene, detection_types[0], msg_when)
            if not success:
              self._logFailure(
                publisher_id,
                f"Camera fail publisher_id={publisher_id} scene={getattr(scene, 'name', None)}")
              return
            jdata_scene['id'] = scene.uid
            jdata_scene['name'] = scene.name
            for detection_type in detection_types:
              jdata_scene['unique_detection_count'] = scene.tracker.getUniqueIDCount(
                detection_type)
              self.publishDetections(
                scene, scene.tracker.currentObjects(detection_type),
                msg_when, detection_type, jdata_scene, camera_id)
          return

        success, scene = self._handleChildSceneObject(
          publisher_id, jdata, detection_types[0], msg_when)
        # (None, None) => dropped: root-scene echo or unresolved sender/parent.
        if success is None:
          return
        sender_id = publisher_id
      else:
        camera_id = sender_id = topic['camera_id']
        outcome = self._processCameraMessage(camera_id, jdata, msg_when, metric_attributes)
        if outcome is None:
          return
        scene, detection_types, success = outcome

      if not success:
        scene_name = scene.name if scene is not None else "unknown"
        self._logFailure(sender_id, f"Camera fail {sender_id} {scene_name}")
        return

      jdata['id'] = scene.uid
      jdata['name'] = scene.name
      for detection_type in detection_types:
        jdata['unique_detection_count'] = scene.tracker.getUniqueIDCount(detection_type)
        self.publishDetections(scene, scene.tracker.currentObjects(detection_type),
                              msg_when, detection_type, jdata, camera_id)
      return

  def _logFailure(self, publisher_id, message):
    """Log an ingest failure at most once per window for each publisher."""
    allowed, suppressed = self._failure_log_limiter.allow(publisher_id)
    if allowed:
      if suppressed:
        message = f"{message} (+{suppressed} suppressed)"
      log.error(message)
    return

  def _processCameraMessage(self, camera_id, jdata, msg_when, metric_attributes):
    """Resolve the camera's scene, apply the PTZ gate and feed the detections to tracking.

    @return (scene, detection_types, success), or None when the message was dropped
    """
    detection_types = jdata['objects'].keys()
    scene = self.cache_manager.sceneWithCameraID(camera_id)
    if scene is None:
      log.error(f"UNKNOWN SENDER: {camera_id}")
      return None

    process, pose_context = self._ptzFilter(scene, camera_id, jdata, msg_when)
    if not process:
      metric_attributes["reason"] = "ptz_dwell"
      metrics.inc_dropped(metric_attributes)
      return None

    # If no detection types in the message, add empty arrays for all tracked types
    # This must be done BEFORE processCameraData so the tracker processes them
    if not detection_types:
      detection_types = list(scene.tracker.trackers.keys())
      for dtype in detection_types:
        jdata['objects'][dtype] = []

    if pose_context is None:
      success = scene.processCameraData(jdata, when=msg_when)
    else:
      success = scene.processCameraData(jdata, when=msg_when, pose_context=pose_context)
    return scene, detection_types, success

  def _handleChildSceneObject(self, sender_id, jdata, detection_type, msg_when):
    """Forward a child scene's objects into its parent scene.

    Unresolved senders/parents return (None, None) without invalidating the
    cache: only a DB change can resolve them, and CMD_DATABASE invalidates then.
    """
    is_remote = False
    sender = self.cache_manager.sceneWithID(sender_id)
    if sender is None:
      remote_sender = self.cache_manager.sceneWithRemoteChildID(sender_id)
      if remote_sender is None:
        self._logFailure(sender_id, f"UNKNOWN SENDER: {sender_id}")
        return None, None
      sender = remote_sender
      is_remote = True

    if not hasattr(sender, 'parent') or sender.parent is None:
      if is_remote:
        recovered = self._parentUidForRemoteChild(sender_id)
        if recovered:
          sender.parent = recovered
          log.info(f"Recovered parent={recovered} for remote child {sender_id}")
        else:
          self._logFailure(sender_id, f"UNKNOWN PARENT: {sender_id}")
          return None, None
      else:
        # Hierarchy publishes (no source_id) from a root scene are not destined
        # for a parent — ignore them rather than failing closed and invalidating
        # the scene cache. (Root scenes no longer self-subscribe for ingest.)
        log.debug("Ignoring hierarchy publish from root scene %s (no parent)",
                  sender_id)
        return None, None

    scene = self.cache_manager.sceneWithID(sender.parent)
    if scene is None:
      self._logFailure(
        sender_id, f"PARENT SCENE NOT FOUND: {sender.parent} for sender {sender.name}")
      return None, None

    success = scene.processSceneData(jdata, sender, sender.cameraPose,
                                     detection_type, when=msg_when)
    return success, scene

  def _scenesForExternalPublisher(self, publisher_id, jdata, msg_when):
    """Resolve which scenes should ingest a publisher-centric external message.

    Manual bindings from CONTROLLER_EXTERNAL_SOURCE_BINDINGS win when present
    for this publisher. Otherwise:
    - ``reference_frame: wgs84`` → every scene with geospatial calibration
      (interim auto-attach until a spatial binder with footprint/handoff policy
      exists)
    - pose omitted → scenes that still hold a live cached pose for this source
    - ``reference_frame: scene`` without a manual binding → no scenes (must be
      explicitly bound)
    """
    explicit = self.external_source_bindings.get(publisher_id)
    if explicit is not None:
      scenes = []
      for scene_uid in explicit:
        scene = self.cache_manager.sceneWithID(scene_uid)
        if scene is None:
          log.warning("External binding scene %s not found for publisher %s",
                      scene_uid, publisher_id)
        else:
          scenes.append(scene)
      return scenes

    pose = jdata.get('pose')
    if pose is None:
      scene_uids = self.external_source_pose_cache.scenesWithLiveCache(
        publisher_id, msg_when)
      scenes = []
      for scene_uid in scene_uids:
        scene = self.cache_manager.sceneWithID(scene_uid)
        if scene is not None:
          scenes.append(scene)
      return scenes

    reference_frame = pose.get('reference_frame')
    if reference_frame == 'wgs84':
      scenes = []
      for scene in self.cache_manager.allScenes():
        if scene.trs_xyz_to_lla is not None:
          scenes.append(scene)
      return scenes

    # scene-frame (and unknown frames) require an explicit manual binding.
    return []

  def _handleExternalSourceObject(self, scene, jdata, detection_type, msg_when):
    """Handle a message from a dynamic external source (physical agent or
    positioning service) publishing under its own publisher id, as
    distinguished from a configured child scene by the presence of
    'source_id' in the payload."""
    source_id = jdata['source_id']
    trusted = source_id in self.trusted_positioning_sources
    jdata = dict(jdata)
    jdata['objects'] = self._ensurePlatformObject(
      jdata.get('objects'), source_id, detection_type)
    objects = jdata['objects']
    pixel_objects, _ = self._partitionExternalObjects(objects)

    camera_pose, pose_state, reason = self.external_source_pose_cache.resolveMessage(
      scene, source_id, jdata, msg_when, trusted_scene_pose=trusted)
    if camera_pose is None:
      log.warning(f"External source pose unavailable for source={source_id} "
                f"scene={scene.uid}: {reason}")
      return True

    accepted, synthetic_intrinsics = self._externalPixelIntrinsics(
      scene, source_id, jdata, pixel_objects, msg_when)
    if not accepted:
      return True

    # Attach after intrinsics resolution so legacy top-level calibration
    # cached by ``_externalPixelIntrinsics`` is visible on this message's
    # platform/frustum snapshot.
    jdata['objects'] = self._attachPlatformCameras(
      jdata['objects'], source_id, pose_state)

    source_track = jdata.get('track')
    observation_groups = self._externalObservationGroups(
      jdata, camera_pose, synthetic_intrinsics)
    category_groups = self._externalObservationGroupsByCategory(
      observation_groups, detection_type)
    for category, groups in category_groups.items():
      self._ingestExternalObservationGroups(
        scene, jdata, groups, source_id, category, source_track, msg_when)
    return True

  @staticmethod
  def _externalDetectionTypes(jdata, detection_type):
    """Include observed categories as well as the external platform category."""
    categories = {detection_type: None}
    observations = list(jdata.get('objects', []))
    for camera in jdata.get('cameras', []):
      observations.extend(camera['objects'])
    for observation in observations:
      categories[observation.get('category', detection_type)] = None
    return list(categories)

  @staticmethod
  def _externalObservationGroupsByCategory(observation_groups, detection_type):
    """Keep each observation's category and camera frame on its tracker path."""
    category_groups = {detection_type: []}
    for observations, camera_pose, intrinsics, camera_id in observation_groups:
      grouped = {}
      for observation in observations:
        category = observation.get('category', detection_type)
        grouped.setdefault(category, []).append(observation)
      for category, objects in grouped.items():
        category_groups.setdefault(category, []).append(
          (objects, camera_pose, intrinsics, camera_id))
    return category_groups

  @staticmethod
  def _ensurePlatformObject(objects, source_id, detection_type):
    """Ensure body observations include the platform at the body origin.

    The platform is a scene object with ``id == source_id`` (trusted identity).
    Adapters may already publish it; otherwise one is synthesized so pose-only
    updates still materialize the platform on the object output path.
    """
    body_objects = [dict(obj) for obj in (objects or [])]
    for obj in body_objects:
      if obj.get('id') != source_id:
        continue
      if ('bounding_box_px' not in obj and 'translation' not in obj
          and 'lat_long_alt' not in obj):
        obj['translation'] = [0.0, 0.0, 0.0]
      if 'category' not in obj:
        obj['category'] = detection_type
      # Identity local attitude so world rotation follows the source pose.
      if 'rotation' not in obj:
        obj['rotation'] = [0.0, 0.0, 0.0, 1.0]
      return body_objects
    body_objects.append({
      'id': source_id,
      'category': detection_type,
      'translation': [0.0, 0.0, 0.0],
      'rotation': [0.0, 0.0, 0.0, 1.0],
    })
    return body_objects

  @staticmethod
  def _platformCamerasFromState(pose_state):
    """Project cached camera config onto the platform object (no observations)."""
    if pose_state is None:
      return None
    cameras = getattr(pose_state, 'cameras', None)
    if cameras is not None:
      return deepcopy(cameras)
    intrinsics = getattr(pose_state, 'intrinsics', None)
    if intrinsics is None:
      return None
    camera = {
      'id': 'default',
      'mount': {
        'translation': [0.0, 0.0, 0.0],
        'rotation': [0.0, 0.0, 0.0, 1.0],
      },
      'intrinsics': deepcopy(intrinsics),
    }
    distortion = getattr(pose_state, 'distortion', None)
    if distortion is not None:
      camera['distortion'] = deepcopy(distortion)
    return [camera]

  @classmethod
  def _attachPlatformCameras(cls, objects, source_id, pose_state):
    """Attach mount/intrinsics to the platform object for Bar A frustum viz."""
    cameras = cls._platformCamerasFromState(pose_state)
    if cameras is None:
      return objects
    attached = []
    for obj in objects:
      if obj.get('id') != source_id:
        attached.append(obj)
        continue
      platform = dict(obj)
      platform['cameras'] = cameras
      attached.append(platform)
    return attached

  @staticmethod
  def _partitionExternalObjects(objects, start_index=0):
    """Split message objects into pixel vs translation paths by index."""
    pixel_objects = []
    translation_objects = []
    for index, obj in enumerate(objects):
      if isinstance(obj.get('bounding_box_px'), dict):
        pixel_objects.append((start_index + index, obj))
      else:
        translation_objects.append((start_index + index, obj))
    return pixel_objects, translation_objects

  @staticmethod
  def _externalObservationGroups(jdata, source_pose, source_intrinsics):
    """Pair body and camera observations with their scene poses and intrinsics."""
    groups = [(jdata.get('objects', []), source_pose, source_intrinsics, None)]
    for camera in jdata.get('cameras', []):
      mount = CameraPose({
        'translation': camera['mount']['translation'],
        'rotation': camera['mount']['rotation'],
        'scale': [1.0, 1.0, 1.0],
      }, None)
      camera_pose = CameraPose(source_pose.pose_mat @ mount.pose_mat, None)
      intrinsics = ExternalSourcePoseCache._validateIntrinsics(
        camera['intrinsics'], camera.get('distortion'))
      groups.append((camera['objects'], camera_pose, intrinsics, camera['id']))
    return groups

  def _ingestExternalObservationGroups(self, scene, jdata, observation_groups,
                                      source_id, detection_type, source_track,
                                      msg_when):
    """Route and ingest all observations as one scene update."""
    all_objects = [
      observation
      for observations, _, _, _ in observation_groups
      for observation in observations
    ]
    tracked_id_counts = self._countExternalObjectIds(all_objects)
    moving_objects = []
    already_tracked_objects = []
    next_index = 0
    for observation_group in observation_groups:
      moving, already_tracked = self._ingestExternalObservationGroup(
        scene, jdata, observation_group, source_id, detection_type,
        source_track, tracked_id_counts, next_index, msg_when)
      moving_objects.extend(moving)
      already_tracked_objects.extend(already_tracked)
      next_index += len(observation_group[0])

    # Always run the tracker, even with zero observations: an accepted message
    # with no detections is an empty measurement (mirroring how empty camera
    # frames are processed), so departed objects age out and the published
    # current-objects state clears instead of freezing until the next
    # detection arrives. Pose-only updates still carry the platform object.
    scene.finishProcessing(
      detection_type, msg_when, moving_objects, already_tracked_objects)

  def _ingestExternalObservationGroup(self, scene, jdata, observation_group,
                                     source_id, detection_type, source_track,
                                     tracked_id_counts, start_index, msg_when):
    """Route and ingest observations belonging to one coordinate frame."""
    observations, camera_pose, intrinsics, camera_id = observation_group
    pixel_objects, translation_objects = self._partitionExternalObjects(
      observations, start_index)
    route_kwargs = {
      'source_id': source_id,
      'scene_uid': scene.uid,
      'detection_type': detection_type,
      'source_track': source_track,
      'tracked_id_counts': tracked_id_counts,
      'msg_when': msg_when,
    }
    routed_pixels = self._routeExternalPixelObjects(pixel_objects, **route_kwargs)
    routed_translations = self._routeExternalObjects(
      translation_objects, **route_kwargs)

    moving, already_tracked = self._ingestExternalPixelObjects(
      scene, routed_pixels, intrinsics, camera_pose, source_id,
      detection_type, source_track, msg_when, camera_id=camera_id)
    translated, trusted = self._ingestExternalTranslationCategories(
      scene, jdata, routed_translations, camera_pose, source_id,
      detection_type, source_track, msg_when)
    moving.extend(translated)
    already_tracked.extend(trusted)
    return moving, already_tracked

  def _routeExternalPixelObjects(self, pixel_objects, **route_kwargs):
    """Discard untracked pixel observations; route the remaining pixel objects."""
    if route_kwargs['source_track'] is False:
      return []
    return self._routeExternalObjects(pixel_objects, **route_kwargs)

  def _ingestExternalTranslationCategories(self, scene, jdata,
                                           routed_translations, camera_pose,
                                           source_id, detection_type,
                                           source_track, msg_when):
    """Ingest platform and observed translations with their respective identity policies."""
    platform = [obj for obj in routed_translations if obj.get('id') == source_id]
    other_objects = [obj for obj in routed_translations if obj.get('id') != source_id]
    moving_objects = []
    already_tracked_objects = []
    for observations, retrack in (
        (platform, False), (other_objects, source_track is not False)):
      if not observations:
        continue
      moving, already_tracked = self._ingestExternalTranslations(
        scene, jdata, observations, camera_pose, source_id,
        detection_type, retrack=retrack, msg_when=msg_when)
      if moving is not None:
        moving_objects.extend(moving)
        already_tracked_objects.extend(already_tracked)
    return moving_objects, already_tracked_objects

  @staticmethod
  def _ingestExternalTranslations(scene, jdata, routed_translations, camera_pose,
                                  source_id, detection_type, *, retrack, msg_when):
    """Create moving objects for routed body/camera-frame translations."""
    routed_jdata = dict(jdata)
    routed_jdata['objects'] = routed_translations
    routed_jdata.pop('track', None)
    routed_source = SimpleNamespace(
      name=source_id,
      uid=source_id,
      retrack=retrack,
    )
    return scene.createMovingObjectsForSceneData(
      routed_jdata, routed_source, camera_pose, detection_type, when=msg_when)

  @staticmethod
  def _countExternalObjectIds(objects):
    """Count non-None object ids within one external message."""
    tracked_id_counts = {}
    for obj in objects:
      source_obj_id = obj.get('id')
      if source_obj_id is not None:
        tracked_id_counts[source_obj_id] = tracked_id_counts.get(source_obj_id, 0) + 1
    return tracked_id_counts

  def _externalPixelIntrinsics(self, scene, source_id, jdata, pixel_objects, msg_when):
    """Resolve intrinsics for pixel detections, caching like pose reuse.

    Returns ``(accepted, intrinsics)``. ``accepted`` is False when pixel
    objects are present but neither the message nor the live pose-cache
    entry provides usable intrinsics (reject the whole message rather than
    partially ingesting co-packaged translation objects). Invalid intrinsics
    that are not needed by this message are logged but do not block it.
    ``intrinsics`` is None when there are no pixel objects.
    """
    if not pixel_objects:
      # Opportunistically refresh cached calibration for later pixel messages.
      if 'intrinsics' in jdata:
        intrinsics, reason = self.external_source_pose_cache.resolveIntrinsics(
          scene.uid, source_id, jdata.get('intrinsics'), jdata.get('distortion'),
          msg_when)
        if intrinsics is None:
          log.warning(f"Ignoring unused external intrinsics: source={source_id} "
                      f"scene={scene.uid}: {reason}")
      return True, None

    intrinsics, reason = self.external_source_pose_cache.resolveIntrinsics(
      scene.uid, source_id, jdata.get('intrinsics'), jdata.get('distortion'),
      msg_when)
    if intrinsics is None:
      log.warning(
        f"Discarding external message with pixel detections: "
        f"source={source_id} scene={scene.uid}: {reason}")
      return False, None
    return True, intrinsics

  def _routeExternalObjects(self, indexed_objects, *, source_id, scene_uid,
                            detection_type, source_track, tracked_id_counts,
                            msg_when):
    """Apply track=false identity claims or track=true synthetic ids."""
    routed_objects = []
    for index, obj in indexed_objects:
      routed_obj = self._routeExternalObject(
        index, obj, source_id=source_id, scene_uid=scene_uid,
        detection_type=detection_type, source_track=source_track,
        tracked_id_counts=tracked_id_counts, msg_when=msg_when)
      if routed_obj is not None:
        routed_objects.append(routed_obj)
    return routed_objects

  def _routeExternalObject(self, index, obj, *, source_id, scene_uid,
                           detection_type, source_track, tracked_id_counts,
                           msg_when):
    """Route one external object; return None when the object is rejected."""
    routed_obj = deepcopy(obj)
    routed_obj['source_id'] = source_id
    routed_obj.pop('track', None)
    # Platform self-object always uses trusted identity (id == source_id).
    if source_track is False or routed_obj.get('id') == source_id:
      return self._routeUntrackedExternalObject(
        routed_obj, source_id=source_id, scene_uid=scene_uid,
        detection_type=detection_type, msg_when=msg_when)
    return self._routeTrackedExternalObject(
      index, routed_obj, source_id=source_id, scene_uid=scene_uid,
      detection_type=detection_type, tracked_id_counts=tracked_id_counts)

  def _routeUntrackedExternalObject(self, routed_obj, *, source_id, scene_uid,
                                    detection_type, msg_when):
    obj_id = routed_obj.get('id')
    if obj_id is None:
      log.warning(
        f"Rejecting external-source object without id: source={source_id} "
        f"scene={scene_uid} category={detection_type} track=false")
      return None
    ok, collision_reason = self.identity_claim_registry.claim(
      scene_uid, detection_type, source_id, obj_id, msg_when)
    if not ok:
      log.warning(
        f"Rejecting external-source object: id={obj_id} from source={source_id} "
        f"scene={scene_uid} category={detection_type}: {collision_reason}")
      return None
    return routed_obj

  @staticmethod
  def _routeTrackedExternalObject(index, routed_obj, *, source_id, scene_uid,
                                  detection_type, tracked_id_counts):
    source_obj_id = routed_obj.get('id')
    if source_obj_id is not None and tracked_id_counts.get(source_obj_id, 0) == 1:
      routed_obj['id'] = f"tracked:{source_id}:{detection_type}:{source_obj_id}"
      return routed_obj
    if source_obj_id is not None:
      log.warning(
        f"Duplicate tracked external object id={source_obj_id} from source={source_id} "
        f"scene={scene_uid} category={detection_type}; ignoring id hint for this message")
    routed_obj['id'] = f"tracked:{source_id}:{detection_type}:{index}"
    return routed_obj

  def _ingestExternalPixelObjects(self, scene, routed_pixel_objects,
                                  synthetic_intrinsics, camera_pose,
                                  source_id, detection_type, source_track, msg_when,
                                  camera_id=None):
    """Create moving objects from routed pixel detections.

    Returns ``(pixel_moving_objects, already_tracked_objects)``.
    """
    if not routed_pixel_objects or synthetic_intrinsics is None:
      return [], []

    # Same camera-ingest gate: external pixel crops must not claim another
    # scene already vetted the embedding provenance.
    stripReidProvenance(routed_pixel_objects)
    scene.convertPixelBoundingBoxesToMeters(
      routed_pixel_objects,
      synthetic_intrinsics.intrinsics,
      synthetic_intrinsics.distortion,
    )
    pixel_camera = SimpleNamespace(
      cameraID=source_id if camera_id is None else f'{source_id}:{camera_id}',
      pose=CameraPose(camera_pose.pose_mat, synthetic_intrinsics),
    )
    if source_track is False:
      # Caller should already have skipped routing; keep this guard so pixel
      # detections never enter the trusted-identity merge path.
      return [], []

    created_pixel_objects = scene.createMovingObjectsForDetection(
      detection_type, routed_pixel_objects, msg_when, pixel_camera)
    return list(created_pixel_objects), []

  @staticmethod
  def _withRemoteChildParent(info, parent_uid):
    """Copy remote-child REST *info* and ensure ``parent`` is set to *parent_uid*."""
    remote_info = dict(info)
    if not remote_info.get('parent'):
      remote_info['parent'] = parent_uid
    return remote_info

  def _subscribeLocalChildLink(self, info, parent_uid, need_subscribe):
    """Refresh local ChildScene link settings and subscribe to child events."""
    child_scene = self.cache_manager.sceneWithID(info['child'])
    if child_scene is None:
      log.warning(
        f"Local child scene {info['child']} not found "
        f"for parent scene {parent_uid}"
      )
      return

    child_scene.retrack = info['retrack']
    # Relying only on SceneSerializer.transform
    # during refreshScenes can leave a stale/identity cameraPose.
    transform = info.get('transform')
    if transform:
      child_scene.cameraPose = CameraPose(transform, None)

    need_subscribe.add((
      PubSub.formatTopic(
        PubSub.EVENT,
        region_type="+",
        event_type="+",
        scene_id=info['child'],
        region_id="+",
      ),
      self.republishEvents,
    ))

  def _parentUidForRemoteChild(self, remote_child_id):
    """Return the parent scene uid that links *remote_child_id*, or None."""
    for scene in self.cache_manager.allScenes():
      results = self.cache_manager.data_source.getChildScenes(scene.uid)
      for info in (results or {}).get('results', []):
        if str(info.get('remote_child_id')) == str(remote_child_id):
          return scene.uid
    return None

  def updateCameras(self):
    for scene in self.scenes:
      for camera in scene.cameras:
        cam = scene.cameras[camera]
        if not hasattr(cam, "pose"):
          self.cache_manager.updateCamera(cam)
    return

  def handleDatabaseMessage(self, client, userdata, message):
    command = str(message.payload.decode("utf-8"))
    if command == "update":
      try:
        self.cache_manager.invalidate()
        self.updateSubscriptions()
        self.updateObjectClasses()
        self.updateCameras()
        self.updateTRSMatrix()
      except Exception as e:
        log.warning("Failed to update database: %s", e)
    return

  # MQTT callbacks
  def onConnect(self, client, userdata, flags, rc):
    log.info("Connected with result code", rc)
    if rc != 0:
      exit(1)
    self.subscribed = set()
    self.updateSubscriptions()
    self.updateObjectClasses()
    self.updateTRSMatrix()
    topic = PubSub.formatTopic(PubSub.CMD_DATABASE)
    self.pubsub.addCallback(topic, self.handleDatabaseMessage)
    log.info("Subscribed to", topic)
    # FIXME - update subscriptions when scenes/sensors/children added/deleted/renamed
    return

  def updateObjectClasses(self):
    results = self.cache_manager.data_source.getAssets()
    if results and 'results' in results:
      for scene in self.scenes:
        if scene.tracker is not None:
          scene.tracker.updateObjectClasses(results['results'])
    return

  def updateTRSMatrix(self):
    for scene in self.cache_manager.allScenes():
      if scene.trs_xyz_to_lla is not None:
        res = self.cache_manager.data_source.setTRSMatrix(scene.uid, scene.trs_xyz_to_lla)
        if res.errors:
          log.info(
                  "Failed to update trs matrix for scene %s. Errors: %s",
                  scene.name,
                  res.errors,
                )
    return

  def republishEvents(self, client, userdata, message):
    """
    Republishes the child analytics under parent topic that
    enables parent to visualize them.
    """
    topic = PubSub.parseTopic(message.topic)
    try:
      msg = orjson.loads(message.payload.decode('utf-8'))
    except (orjson.JSONDecodeError, UnicodeDecodeError) as e:
      log.error(f"Invalid event payload on {message.topic}: {e}")
      return
    if not isinstance(msg, dict) or not isinstance(msg.get('metadata'), dict):
      log.error(f"Malformed event payload on {message.topic}")
      return

    sender_id = topic['scene_id']
    sender = self.cache_manager.sceneWithID(sender_id)
    if sender is None:
      remote_sender = self.cache_manager.sceneWithRemoteChildID(sender_id)
      if remote_sender is None:
        log.error(f"UNKNOWN SENDER: {sender_id}")
        return
      else:
        sender = remote_sender

    if not hasattr(sender, 'parent') or sender.parent is None:
      log.error(f"UNKNOWN PARENT: {sender_id}")
      return

    scene = self.cache_manager.sceneWithID(sender.parent)
    event_topic = PubSub.formatTopic(PubSub.EVENT,
                                      region_type=topic['region_type'], event_type=topic['event_type'],
                                      scene_id=scene.uid, region_id=topic['region_id'])

    self.transformObjectsinEvent(msg, sender)

    msg['metadata'] = applyChildTransform(msg['metadata'], sender.cameraPose)
    if 'from_child_scene' not in msg['metadata']:
      msg['metadata']['from_child_scene'] = sender.name
    else:
      msg['metadata']['from_child_scene'] = sender.name + " > " + msg['metadata']['from_child_scene']
    self.pubsub.publish(event_topic, orjson.dumps(msg, option=orjson.OPT_SERIALIZE_NUMPY))
    return

  def transformObjectsinEvent(self, event, sender):
    keys = ['objects', 'entered', 'exited']
    for k in keys:
      if k == 'exited':
        for i, obj in enumerate(event[k]):
          event[k][i]['object']['translation'] = sender.cameraPose.cameraPointToWorldPoint(
                                                            Point(obj['object']['translation'])).asNumpyCartesian.tolist()
      else:
        for i, obj in enumerate(event[k]):
          event[k][i]['translation'] = sender.cameraPose.cameraPointToWorldPoint(
                                                            Point(obj['translation'])).asNumpyCartesian.tolist()
    return

  def updateSubscriptions(self):
    """Reconcile local and remote MQTT subscriptions with current configuration."""
    log.debug("UPDATE SUBSCRIPTIONS")
    if not hasattr(self, 'subscribed'):
      self.subscribed = set()
    if not hasattr(self, 'subscribed_children'):
      self.subscribed_children = {}

    previous_children = self.subscribed_children
    required_children = {}
    children_to_start = []
    children_to_stop = []
    need_subscribe = set()

    self.scenes = self.cache_manager.allScenes()
    self._addPTZSubscriptions(need_subscribe)

    # One wildcard covers configured children and dynamic agents on:
    # scenescape/external/{publisher_id}/{thing_type}
    need_subscribe.add((
      PubSub.formatTopic(
        PubSub.DATA_EXTERNAL,
        scene_id="+",
        thing_type="+",
      ),
      self.handleMovingObjectMessage,
    ))
    if getattr(self, 'reid_ownership_mode', 'controller') == 'service':
      need_subscribe.add((
        PubSub.formatTopic(
          PubSub.DATA_REID_OWNERSHIP,
          scene_id="+",
          thing_type="+",
        ),
        self.handleReidOwnershipMessage,
      ))

    def connectionConfig(info):
      """Return fields that require replacing a remote MQTT connection."""
      return (
        str(info.get('remote_child_id')),
        info.get('host_name'),
        info.get('mqtt_username'),
        info.get('mqtt_password'),
      )

    for scene in self.scenes:
      for camera_id in scene.cameras:
        need_subscribe.add((
          PubSub.formatTopic(
            PubSub.DATA_CAMERA,
            camera_id=camera_id,
          ),
          self.handleMovingObjectMessage,
        ))

      if not hasattr(scene, 'children'):
        continue

      child_scenes = self.cache_manager.data_source.getChildScenes(scene.uid)
      if not child_scenes or 'results' not in child_scenes:
        log.warning(
          f"Failed to load child scenes for parent scene {scene.uid}"
        )
        continue

      for info in child_scenes.get('results', []):
        if info['child_type'] == 'local':
          self._subscribeLocalChildLink(info, scene.uid, need_subscribe)
          continue

        remote_info = self._withRemoteChildParent(info, scene.uid)
        remote_child_id = str(remote_info['remote_child_id'])
        existing_child = previous_children.get(remote_child_id)

        existing_config = None
        if existing_child is not None:
          existing_config = connectionConfig(existing_child.remote_config)

        required_config = connectionConfig(remote_info)

        if existing_child is not None and existing_config == required_config:
          # Keep the existing MQTT connection and its network-loop thread.
          child_obj = existing_child

        # Refresh non-connection metadata without replacing the controller.
          child_obj.remote_config = dict(remote_info)
          child_obj.child_name = remote_info['name']
          child_obj.child_link_uid = remote_info.get('uid')

          log.debug(
            f"Reusing remote-child controller: "
            f"child={remote_child_id} controller={id(child_obj)}"
          )
        else:
          # Construction establishes the MQTT socket in the current
          # ChildSceneController implementation, but callbacks are not processed
          # until loopStart() is called below.
          child_obj = ChildSceneController(
            self.root_cert,
            remote_info,
            self,
          )
          children_to_start.append(child_obj)

          if existing_child is not None:
            children_to_stop.append(existing_child)
            log.info(
              f"Replacing reconfigured remote child: "
              f"child={remote_child_id} "
              f"old_controller={id(existing_child)} "
              f"new_controller={id(child_obj)}"
            )
          else:
            log.info(
              f"Adding remote child: "
              f"child={remote_child_id} controller={id(child_obj)}"
            )

        required_children[remote_child_id] = child_obj

        # Keep the remote-child scene descriptor when the connection is retained.
        # Scene.deserialize() creates a tracker and native threads, so calling it
        # during every parent-MQTT reconnect leaks resources.
        descriptor = self.cache_manager.cached_child_transforms_by_uid.get(
          remote_child_id
        )

        if descriptor is None:
          # New remote child: create its transform descriptor before its MQTT loop
          # can invoke callbacks.
          descriptor = Scene.deserialize(remote_info)
          self.cache_manager.cached_child_transforms_by_uid[remote_child_id] = \
            descriptor
        else:
          # Existing remote child: refresh transform/configuration in place without
          # creating another tracker/thread set.
          descriptor.updateScene(remote_info)

        need_subscribe.add((
          PubSub.formatTopic(
            PubSub.SYS_CHILDSCENE_STATUS,
            scene_id=remote_child_id,
          ),
          child_obj.publishStatus,
        ))

    # Find children which no longer exist in the configuration.
    removed_child_ids = set(previous_children) - set(required_children)
    for remote_child_id in removed_child_ids:
      child_obj = previous_children[remote_child_id]
      children_to_stop.append(child_obj)

      self.cache_manager.cached_child_transforms_by_uid.pop(
        remote_child_id,
        None,
      )

      log.debug(
        f"Removing remote child: "
        f"child={remote_child_id} controller={id(child_obj)}"
      )

    retained_child_ids = {
      child_id
      for child_id in set(previous_children) & set(required_children)
      if previous_children[child_id] is required_children[child_id]
    }

    log.debug(
      f"Remote-child reconciliation: "
      f"existing={len(previous_children)} "
      f"required={len(required_children)} "
      f"retained={len(retained_child_ids)} "
      f"starting={len(children_to_start)} "
      f"stopping={len(children_to_stop)}"
    )

    # Commit the authoritative controller collection before starting any new
    # MQTT network-loop threads. Remote callbacks can execute immediately after
    # loopStart().
    self.subscribed_children = required_children

    new_subscriptions = need_subscribe - self.subscribed
    old_subscriptions = self.subscribed - need_subscribe

    for topic, callback in old_subscriptions:
      self.pubsub.removeCallback(topic)
      log.info("Unsubscribed from", topic)

    for topic, callback in new_subscriptions:
      self.pubsub.addCallback(topic, callback)
      log.info("Subscribed to", topic)

    self.subscribed = need_subscribe

    # Shut down removed/replaced clients after parent callback reconciliation.
    for child_obj in children_to_stop:
      log.debug(
        f"Stopping remote-child MQTT loop: "
        f"child={child_obj.child_id} controller={id(child_obj)}"
      )
      try:
        child_obj.client.disconnect()
      except Exception as e:
        log.warning(
          f"Failed to disconnect remote child {child_obj.child_id}: {e}"
        )
      finally:
        child_obj.loopStop()

    # Start only newly created clients. Retained clients keep their existing
    # network loops and automatic Paho reconnection behavior.
    for child_obj in children_to_start:
      log.debug(
        f"Starting remote-child MQTT loop: "
        f"child={child_obj.child_id} controller={id(child_obj)}"
      )
      child_obj.loopStart()

    return
