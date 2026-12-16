# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import orjson
from collections import defaultdict
from itertools import chain
from pathlib import Path

from analytics.adapters.scene_model import AnalyticsScene
from analytics.event_publisher import publish_events
from analytics.reid_identity import REID_DECISION_TOPIC, ReidIdentityMap
from scene_common.cache_manager import CacheManager
from scene_common.detections_builder import buildDetectionsList, computeCameraBounds
from scene_common import log
from scene_common.geometry import Point
from scene_common.mqtt import PubSub
from scene_common.options import (
  POSE_CLASS_CALIBRATION,
  POSE_CLASS_LIVE,
  POSE_ORIGIN_UNKNOWN,
  make_pose_provenance,
)
from scene_common.schema import SchemaValidation
from scene_common.timestamp import get_epoch_time, get_iso_time
from scene_common.transform import applyChildTransform

AVG_FRAMES = 100
# Publisher-only agent fields; left on external/{scene_uid}/+ they are rejected on re-ingest.
HIERARCHY_STRIPPED_FIELDS = ('source_id', 'pose', 'track')


class AnalyticsService:
  """MQTT controller for the standalone analytics service.

  Successor to Controller-proper scene analytics (regions, tripwires, sensors,
  regulated publish). Consumes tracked objects over MQTT instead of an
  in-process tracker. Tracker, Re-ID, pose-adjustment, NTP, and camera-data
  paths are not included. Instantiate and call loopForever() to run.
  """

  def __init__(self, rewrite_all_time, mqtt_broker,
               mqtt_auth, rest_url, rest_auth, client_cert, root_cert,
               schema_file, visibility_topic, data_source,
               scene_data_schema_file=None, hierarchy=False):
    self.cert = client_cert
    # Publish external/ and republish child events; must stay off next to a Controller.
    self.hierarchy = hierarchy
    self.root_cert = root_cert
    self.rewrite_all_time = rewrite_all_time
    self.regulate_cache = {}
    self.mqtt_auth = mqtt_auth
    # track_id -> gid decisions from reid-service, applied to scene data.
    self.reid_identities = ReidIdentityMap()

    self.schema_val = SchemaValidation(schema_file, is_multi_message=True)

    self.scene_data_schema_validator = None
    if scene_data_schema_file and Path(scene_data_schema_file).exists():
      try:
        self.scene_data_schema_validator = SchemaValidation(
          scene_data_schema_file, is_multi_message=False,
        )
        log.info(f"Scene-data schema validator initialized from {scene_data_schema_file}")
      except Exception as e:
        log.error(f"Failed to initialize scene-data schema validator: {e}")

    self.pubsub = PubSub(mqtt_auth, client_cert, root_cert, mqtt_broker, keepalive=60)
    self.pubsub.onConnect = self.onConnect
    self.pubsub.connect()

    self.cache_manager = CacheManager(
      data_source,
      rest_url,
      rest_auth,
      root_cert,
      scene_cls=AnalyticsScene,
    )

    self.visibility_topic = visibility_topic
    self.scenes = []
    log.info(f"AnalyticsService: visibility on {self.visibility_topic} topic")
    log.info(f"AnalyticsService: hierarchy {'on' if self.hierarchy else 'off'}")
    return

  def loopForever(self):
    return self.pubsub.loopForever()

  # ------------------------------------------------------------------
  # Publication
  # ------------------------------------------------------------------

  def publishDetections(self, scene, objects, ts, otype, jdata, camera_id, observation_scene=None):
    if not hasattr(scene, 'lastPubCount'):
      scene.lastPubCount = {}
    if not hasattr(scene, 'last_published_detection'):
      scene.last_published_detection = defaultdict(lambda: None)
    self.publishRegulatedDetections(scene, objects, otype, jdata, camera_id, observation_scene)
    self.publishRegionDetections(scene, objects, otype, jdata)
    if self.hierarchy:
      self.publishExternalDetections(scene, objects, otype, jdata, observation_scene)
    return

  def shouldPublish(self, last, now, max_delay):
    return last is None or now - last >= max_delay

  def publishExternalDetections(self, scene, objects, otype, jdata, observation_scene=None):
    """Publish *scene* output on external/{scene_uid}/{otype} for linked parent scenes."""
    now = get_epoch_time()
    if not self.shouldPublish(scene.last_published_detection[otype], now,
                              1 / scene.external_update_rate):
      return
    scene.last_published_detection[otype] = now

    external = {k: v for k, v in jdata.items() if k not in HIERARCHY_STRIPPED_FIELDS}
    # Tracker-path scenes carry no embedding; withholding keeps ReID evidence off the wire.
    external['objects'] = buildDetectionsList(
      objects, observation_scene or scene, self.visibility_topic == 'unregulated',
      include_sensors=True, attach_reid_provenance=True, withhold_reid=True,
    )
    self.pubsub.publish(
      PubSub.formatTopic(PubSub.DATA_EXTERNAL, scene_id=scene.uid, thing_type=otype),
      orjson.dumps(external, option=orjson.OPT_SERIALIZE_NUMPY),
    )
    return

  @staticmethod
  def _camera_state(camera):
    pose = camera.pose
    scale = pose.scale
    if hasattr(scale, "tolist"):
      scale = scale.tolist()
    pose_locked = bool(getattr(camera, 'pose_locked', False))
    provenance = getattr(camera, 'pose_provenance', None)
    if not isinstance(provenance, dict) or 'class' not in provenance:
      provenance = make_pose_provenance(POSE_CLASS_CALIBRATION, POSE_ORIGIN_UNKNOWN)
    pose_class = provenance.get('class', POSE_CLASS_CALIBRATION)
    # ADR 18: dynamic_pose is a deprecated alias of pose_provenance.class === "live".
    # UI still gates on pose_locked separately; do not fold lock into this alias.
    live = pose_class == POSE_CLASS_LIVE
    return {
      'id': camera.cameraID,
      'translation': pose.translation.asNumpyCartesian.tolist(),
      'rotation': pose.quaternion_rotation.tolist(),
      'scale': list(scale),
      'pose_locked': pose_locked,
      'pose_provenance': {
        'class': pose_class,
        'origin': provenance.get('origin', POSE_ORIGIN_UNKNOWN),
        **({'updated_at': provenance['updated_at']}
           if provenance.get('updated_at') is not None else {}),
      },
      'dynamic_pose': live,
    }

  @staticmethod
  def _serialize_cameras(scene):
    return [AnalyticsService._camera_state(camera) for camera in scene.cameras.values()
            if getattr(camera, 'pose', None) is not None]

  def calculateRate(self):
    now = get_epoch_time()
    if not hasattr(self, "regulate_rate"):
      self.regulate_last = now
      self.regulate_rate = 1
    delta = now - self.regulate_last
    self.regulate_rate *= AVG_FRAMES
    self.regulate_rate += delta
    self.regulate_rate /= AVG_FRAMES + 1
    self.regulate_last = now
    return self.regulate_rate

  def _prepare_observation_scene(self, scene_obj, jdata, camera_id):
    """Return a scene snapshot with this message's effective camera pose."""
    scene_uid = scene_obj.uid
    if scene_uid not in self.regulate_cache:
      self.regulate_cache[scene_uid] = {
        'objects': {}, 'rate': {}, 'last': None,
      }
    message_camera_id = jdata.get('camera_id') or camera_id
    return scene_obj.cameraSnapshot(
      message_camera_id,
      extrinsics=jdata.get('extrinsics'),
      intrinsics=jdata.get('intrinsics'),
      distortion=jdata.get('distortion'),
      resolution=jdata.get('resolution'),
    )

  def publishRegulatedDetections(self, scene_obj, msg_objects, otype, jdata, camera_id,
                                observation_scene=None):
    update_rate = self.calculateRate()
    scene_uid = scene_obj.uid
    if observation_scene is None:
      observation_scene = self._prepare_observation_scene(scene_obj, jdata, camera_id)
    scene = self.regulate_cache[scene_uid]

    scene['objects'][otype] = buildDetectionsList(
      msg_objects, observation_scene,
      self.visibility_topic == 'unregulated',
      include_sensors=True, include_region_dwell=True,
    )

    # Derive camera rate from object visibility (no single camera_id in analytics)
    if 'rate' in jdata:
      camera_ids = set()
      for obj in jdata.get('objects', []):
        camera_ids.update(obj.get('visibility', []))
      scene_rate = jdata['rate']
      configured_cameras = set(observation_scene.cameras.keys())
      for cam_id in camera_ids:
        if cam_id in configured_cameras:
          scene['rate'][cam_id] = scene_rate

    now = get_epoch_time()
    if self.shouldPublish(scene['last'], now, 1 / scene_obj.regulated_rate):
      objects = self._reproject_cached_objects(
        scene['objects'], scene_obj, observation_scene, otype, msg_objects)

      new_jdata = {
        'timestamp': jdata['timestamp'],
        'objects': objects,
        'id': jdata['id'],
        'name': jdata['name'],
        'scene_rate': round(1 / update_rate, 1),
        'rate': scene['rate'],
        'cameras': self._serialize_cameras(observation_scene),
      }
      if 'unique_detection_count' in jdata:
        new_jdata['unique_detection_count'] = jdata['unique_detection_count']
      jstr = orjson.dumps(new_jdata, option=orjson.OPT_SERIALIZE_NUMPY)
      self.pubsub.publish(PubSub.formatTopic(PubSub.DATA_REGULATED, scene_id=scene_uid), jstr)
      scene['last'] = now
    return

  def _reproject_cached_objects(self, cached, scene, observation_scene, otype, msg_objects):
    objects = list(chain.from_iterable(cached.values()))
    if self.visibility_topic != 'regulated':
      return objects
    for category, detections in cached.items():
      tracked = msg_objects if category == otype else scene.getTrackedObjects(category)
      lookup = {obj.gid: obj for obj in tracked}
      for detection in detections:
        obj = lookup.get(detection['id'])
        if obj is not None:
          self._refresh_cached_visibility(obj, detection)
          computeCameraBounds(observation_scene, obj, detection)
    return objects

  @staticmethod
  def _refresh_cached_visibility(obj, detection):
    if getattr(obj, '_visibility_from_producer', None) is False:
      detection['visibility'] = getattr(obj, 'visibility', None) or []

  def publishRegionDetections(self, scene, objects, otype, jdata):
    current_time = get_epoch_time(jdata['timestamp'])
    for rname in scene.regions:
      robjects = [obj for obj in objects if rname in obj.chain_data.regions]
      region_objects = buildDetectionsList(
        robjects, scene, False,
        include_sensors=True, include_region_dwell=True,
        current_time=current_time,
      )
      olen = len(region_objects)
      rid = scene.name + "/" + rname + "/" + otype
      if olen > 0 or rid not in scene.lastPubCount or scene.lastPubCount[rid] > 0:
        region_jdata = dict(jdata)
        region_jdata['objects'] = region_objects
        jstr = orjson.dumps(region_jdata, option=orjson.OPT_SERIALIZE_NUMPY)
        self.pubsub.publish(
          PubSub.formatTopic(PubSub.DATA_REGION, scene_id=scene.uid,
                             region_id=rname, thing_type=otype),
          jstr,
        )
        scene.lastPubCount[rid] = olen
    return

  # ------------------------------------------------------------------
  # Message handlers
  # ------------------------------------------------------------------

  def handleSceneDataMessage(self, client, userdata, message):
    """Handle tracked-object messages from Tracker or Scene Controller."""
    topic = PubSub.parseTopic(message.topic)
    try:
      jdata = orjson.loads(message.payload.decode('utf-8'))
    except (orjson.JSONDecodeError, UnicodeDecodeError) as e:
      log.error(f"Invalid scene data payload on {message.topic}: {e}")
      return

    scene_id = topic['scene_id']
    detection_type = topic['thing_type']
    log.debug(f"Scene data: scene={scene_id}, type={detection_type}, "
              f"objects={len(jdata.get('objects', []))}")

    scene = self.cache_manager.sceneWithID(scene_id)
    if scene is None:
      log.warning(f"Unknown scene_id={scene_id}")
      return

    if self.scene_data_schema_validator is not None:
      if not self.scene_data_schema_validator.validate(jdata, check_format=True):
        log.error(f"Scene data validation failed for scene={scene_id}, type={detection_type}")
        return

    # Swap Tracker ids for re-identified gids before regions/events/regulated
    # output see the objects (the Controller did this in its scene output).
    self.reid_identities.apply(
      scene_id, detection_type, jdata.get('objects', []),
      rename_object=scene.updateTrackedObjectId,
    )
    unique_count = self.reid_identities.uniqueDetectionCount(scene_id, detection_type)
    if unique_count is not None:
      jdata['unique_detection_count'] = unique_count

    scene.updateTrackedObjects(detection_type, jdata.get('objects', []))
    analytics_objects = scene.getTrackedObjects(detection_type)
    msg_when = get_epoch_time(jdata.get('timestamp'))

    # Prefer producer-supplied visibility; fill gaps before events so event
    # payloads and regulated output share the same camera ID lists.
    observation_scene = self._prepare_observation_scene(scene, jdata, None)
    observation_scene._updateVisible(scene.getAllTrackedObjects())
    scene._updateEvents(detection_type, msg_when, analytics_objects,
                        publish_fn=self.pubsub.publish)
    self.publishDetections(scene, analytics_objects, msg_when, detection_type, jdata, None,
                           observation_scene)
    return

  def republishEvents(self, client, userdata, message):
    """Republish a child scene event on the parent scene topic in the parent frame."""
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
      sender = self.cache_manager.sceneWithRemoteChildID(sender_id)
    if sender is None:
      log.error(f"UNKNOWN SENDER: {sender_id}")
      return
    if getattr(sender, 'parent', None) is None or getattr(sender, 'cameraPose', None) is None:
      log.error(f"UNKNOWN PARENT: {sender_id}")
      return
    scene = self.cache_manager.sceneWithID(sender.parent)
    if scene is None:
      log.error(f"UNKNOWN PARENT: {sender.parent} of {sender_id}")
      return

    self.transformObjectsinEvent(msg, sender)
    msg['metadata'] = applyChildTransform(msg['metadata'], sender.cameraPose)
    if 'from_child_scene' not in msg['metadata']:
      msg['metadata']['from_child_scene'] = sender.name
    else:
      msg['metadata']['from_child_scene'] = (
        sender.name + " > " + msg['metadata']['from_child_scene'])
    event_topic = PubSub.formatTopic(
      PubSub.EVENT, region_type=topic['region_type'], event_type=topic['event_type'],
      scene_id=scene.uid, region_id=topic['region_id'])
    self.pubsub.publish(event_topic, orjson.dumps(msg, option=orjson.OPT_SERIALIZE_NUMPY))
    return

  @staticmethod
  def transformObjectsinEvent(event, sender):
    """Move event object translations from the child frame into the parent frame."""
    for key in ('objects', 'entered', 'exited'):
      for i, obj in enumerate(event[key]):
        target = obj['object'] if key == 'exited' else obj
        target['translation'] = sender.cameraPose.cameraPointToWorldPoint(
          Point(target['translation'])).asNumpyCartesian.tolist()
    return

  def handleReidDecisionMessage(self, client, userdata, message):
    """Record a reid-service identity decision (scenescape/data/reid/+/+)."""
    self.reid_identities.update(message.payload)
    return

  def handleSensorMessage(self, client, userdata, message):
    """Handle sensor data messages."""
    try:
      jdata = orjson.loads(message.payload.decode('utf-8'))
    except (orjson.JSONDecodeError, UnicodeDecodeError) as e:
      log.error(f"Invalid sensor payload on {message.topic}: {e}")
      return

    if not self.schema_val.validateMessage("singleton", jdata, check_format=True):
      return

    sensor_id = jdata['id']
    scene = self.cache_manager.sceneWithSensorID(sensor_id)
    if scene is None:
      return

    if self.rewrite_all_time:
      ts = get_epoch_time()
      jdata['timestamp'] = get_iso_time(ts)
    else:
      ts = get_epoch_time(jdata['timestamp'])

    if not scene.processSensorData(jdata, when=ts):
      log.error("Sensor fail", sensor_id)
      self.cache_manager.invalidate()
      return

    jdata['scene_id'] = scene.uid
    jdata['scene_name'] = scene.name
    publish_events(scene, jdata['timestamp'], self.pubsub.publish)
    return

  def _publishRetainedCatalog(self, topic_id, scene_id, payload):
    """Publish *payload* as the last-known catalog for *scene_id* (retained)."""
    topic = PubSub.formatTopic(topic_id, scene_id=scene_id)
    self.pubsub.publish(
      topic, orjson.dumps(payload).decode('utf-8'), qos=1, retain=True)
    return topic

  def publishTripwiresForScene(self, scene):
    """Publish the current tripwire catalog for *scene* as retained state."""
    result = self.cache_manager.data_source.getTripwires({'scene': scene.uid})
    if result.errors:
      log.warning(f"Failed to fetch tripwires for scene {scene.uid}: {result.errors}")
      return
    tripwires = [
      {'title': t.get('name', ''), 'uuid': t.get('uid', ''), 'points': t.get('points', [])}
      for t in result.get('results', [])
    ]
    topic = self._publishRetainedCatalog(
      PubSub.DATA_CHILD_TRIPWIRES, scene.uid, tripwires)
    log.debug(f"Published {len(tripwires)} tripwire(s) for scene {scene.uid} on {topic}")
    return

  def publishRoisForScene(self, scene):
    """Publish the current ROI catalog for *scene* as retained state."""
    result = self.cache_manager.data_source.getRegions({'scene': scene.uid})
    if result.errors:
      log.warning(f"Failed to fetch rois for scene {scene.uid}: {result.errors}")
      return
    rois = []
    for region in result.get('results', []):
      color_ranges = region.get('color_ranges') or {}

      rois.append({
        'title': region.get('name', ''),
        'uuid': region.get('uid', ''),
        'points': region.get('points', []),
        'volumetric': region.get('volumetric', False),
        'height': region.get('height', 1),
        'buffer_size': region.get('buffer_size', 0),
        'type': region.get('roi_type', ''),
        'sectors': {
          'thresholds': color_ranges.get('sectors', []),
          'range_max': color_ranges.get('range_max', 0),
        },
      })
    topic = self._publishRetainedCatalog(PubSub.DATA_CHILD_ROIS, scene.uid, rois)
    log.debug(f"Published {len(rois)} roi(s) for scene {scene.uid} on {topic}")
    return

  def publishSensorsForScene(self, scene):
    """Publish the current generic sensor catalog for *scene* as retained state."""
    result = self.cache_manager.data_source.getSensors({'scene': scene.uid})
    if result.errors:
      log.warning(f"Failed to fetch sensors for scene {scene.uid}: {result.errors}")
      return

    sensors = []
    for sensor in result.get('results', []):
      center = sensor.get('center') or [None, None]
      color_ranges = sensor.get('color_ranges') or {}
      sensors.append({
        'title': sensor.get('name', ''),
        'uuid': sensor.get('uid') or sensor.get('sensor_id', ''),
        'area': sensor.get('area'),
        'radius': sensor.get('radius'),
        'x': center[0] if len(center) > 0 else None,
        'y': center[1] if len(center) > 1 else None,
        'points': sensor.get('points', []),
        'sectors': {
          'thresholds': color_ranges.get('sectors', []),
          'range_max': color_ranges.get('range_max', 0),
        },
        'singleton_type': sensor.get('singleton_type'),
      })

    topic = self._publishRetainedCatalog(PubSub.DATA_CHILD_SENSORS, scene.uid, sensors)
    log.debug(f"Published {len(sensors)} sensor(s) for scene {scene.uid} on {topic}")
    return

  def clearCatalogForScene(self, scene_id):
    """Overwrite retained catalogs so a removed scene does not leave stale state."""
    self._publishRetainedCatalog(PubSub.DATA_CHILD_TRIPWIRES, scene_id, [])
    self._publishRetainedCatalog(PubSub.DATA_CHILD_ROIS, scene_id, [])
    self._publishRetainedCatalog(PubSub.DATA_CHILD_SENSORS, scene_id, [])
    log.debug(f"Cleared retained analytics catalog for scene {scene_id}")
    return

  def handleDatabaseMessage(self, client, userdata, message):
    command = str(message.payload.decode("utf-8"))
    if command == "update":
      try:
        self.updateSubscriptions()
        self.updateRegulateCache()
        for scene in getattr(self, 'scenes', []):
          self.publishTripwiresForScene(scene)
          self.publishRoisForScene(scene)
          self.publishSensorsForScene(scene)
      except Exception as e:
        log.warning("Failed to update database: %s", e)
    return

  # ------------------------------------------------------------------
  # MQTT lifecycle
  # ------------------------------------------------------------------

  def onConnect(self, client, userdata, flags, rc):
    log.info("Connected with result code", rc)
    if rc != 0:
      exit(1)
    self.subscribed = set()
    self.updateSubscriptions()
    self.pubsub.addCallback(PubSub.formatTopic(PubSub.CMD_DATABASE), self.handleDatabaseMessage)
    log.info("Subscribed to", PubSub.formatTopic(PubSub.CMD_DATABASE))
    self.pubsub.addCallback(REID_DECISION_TOPIC, self.handleReidDecisionMessage)
    log.info("Subscribed to", REID_DECISION_TOPIC)
    for scene in getattr(self, 'scenes', []):
      self.publishTripwiresForScene(scene)
      self.publishRoisForScene(scene)
      self.publishSensorsForScene(scene)
    return

  def updateSubscriptions(self):
    log.debug("UPDATE SUBSCRIPTIONS")
    self.cache_manager.invalidate()
    if not hasattr(self, 'subscribed'):
      self.subscribed = set()
    need_subscribe = set()

    previous_ids = {str(s.uid) for s in getattr(self, 'scenes', [])}
    self.scenes = self.cache_manager.allScenes()
    current_ids = {str(s.uid) for s in self.scenes}
    for scene in self.scenes:
      need_subscribe.add((
        PubSub.formatTopic(PubSub.DATA_SCENE, scene_id=scene.uid, thing_type="+"),
        self.handleSceneDataMessage,
      ))
      for sensor in scene.sensors:
        need_subscribe.add((
          PubSub.formatTopic(PubSub.DATA_SENSOR, sensor_id=sensor),
          self.handleSensorMessage,
        ))
      if self.hierarchy and getattr(scene, 'parent', None) is not None:
        need_subscribe.add((
          PubSub.formatTopic(PubSub.EVENT, region_type="+", event_type="+",
                             scene_id=scene.uid, region_id="+"),
          self.republishEvents,
        ))

    new = need_subscribe - self.subscribed
    old = self.subscribed - need_subscribe
    for topic, callback in old:
      self.pubsub.removeCallback(topic)
      log.info("Unsubscribed from", topic)
    for topic, callback in new:
      self.pubsub.addCallback(topic, callback)
      log.info("Subscribed to", topic)
    self.subscribed = need_subscribe
    for scene_id in previous_ids - current_ids:
      self.clearCatalogForScene(scene_id)
    return

  def updateRegulateCache(self):
    scene_ids = {s.uid for s in self.scenes}
    for scene_id in list(self.regulate_cache.keys()):
      if scene_id not in scene_ids:
        self.regulate_cache.pop(scene_id)
    return
