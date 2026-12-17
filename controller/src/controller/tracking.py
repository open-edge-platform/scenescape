# SPDX-FileCopyrightText: (C) 2022 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from queue import Queue
from threading import Lock, Thread
import time
import traceback

from controller.moving_object import (DEFAULT_EDGE_LENGTH,
                                      DEFAULT_TRACKING_RADIUS, ATagObject,
                                      MovingObject)
from controller.uuid_manager import UUIDManager
from scene_common import log
from scene_common.options import TYPE_1
import uuid
from controller.observability import metrics

object_classes = {
  # class
  'apriltag': {'class': ATagObject}
}

MAX_UNRELIABLE_TIME = 0.3333
NON_MEASUREMENT_TIME_DYNAMIC = 0.2666
NON_MEASUREMENT_TIME_STATIC = 0.5333
EFFECTIVE_OBJECT_UPDATE_RATE = 15
DEFAULT_SUSPENDED_TRACK_TIMEOUT_SECS = 60.0

# Upper bound for join() to drain and stop all category threads
JOIN_TIMEOUT_SECS = 5.0

# Queue mode constants for tracking operation
STREAMING_MODE = False  # (DEFAULT) Objects from one source (camera) at a time are put into the queue
BATCHED_MODE = True     # Objects from multiple sources are aggregated together and put into the queue

class Tracking(Thread):
  def __init__(self, reid_config_data=None):
    super().__init__()
    self.trackers = {}
    self.all_tracker_objects = self.curObjects = []
    self.already_tracked_objects = []
    self.queue = Queue()
    self.reid_config_data = reid_config_data if reid_config_data else {}
    self.uuid_manager = UUIDManager(reid_config_data=self.reid_config_data)
    self.observation_processor = None
    self._joined = False
    self._lifecycle_lock = Lock()
    return

  def getUniqueIDCount(self, category):
    tracker = self.trackers.get(category, None)
    if tracker:
      return tracker.uuid_manager.unique_id_count
    log.warning("No tracker for category", category)
    return 0

  def getMaxResolvedIdentities(self, category):
    """Number of distinct identities ReID has resolved for this category."""
    tracker = self.trackers.get(category, None)
    if tracker:
      return tracker.uuid_manager.max_resolved_identities
    log.warning("No tracker for category", category)
    return 0

  def updateReidConfig(self, reid_config_data=None):
    """Update ReID behavior in-place for this tracker and all child trackers."""
    self.reid_config_data = reid_config_data if reid_config_data else {}
    self.uuid_manager.updateReidConfig(self.reid_config_data)
    for tracker in self.trackers.values():
      tracker.updateReidConfig(self.reid_config_data)
    return

  def trackObjects(self, objects, already_tracked_objects, when, categories, \
                   ref_camera_frame_rate, \
                   max_unreliable_time, \
                   non_measurement_time_dynamic, \
                   non_measurement_time_static, \
                   use_tracker=True):

    self._createTrackers(categories, max_unreliable_time, non_measurement_time_dynamic, non_measurement_time_static, ref_camera_frame_rate)
    if self._joined:
      # No work is accepted once join() has run.
      return

    if not categories:
      categories = list(self.trackers.keys())
    for category in categories:
      new_objects = [obj for obj in objects if obj.category == category]
      self._dispatchCategory(
        category, new_objects, when, already_tracked_objects, use_tracker)
    return

  def _dispatchCategory(self, category, new_objects, when, already_tracked_objects, use_tracker):
    """Hand one category's objects to its tracker thread, or label them when tracking is off."""
    if not use_tracker:
      for obj in new_objects:
        obj.oid = str(uuid.uuid4())
        obj.setGID(obj.oid)
      # No threading when tracker is not used. Thus creating a copy is not required.
      self.trackers[category].all_tracker_objects = self.trackers[category].curObjects = new_objects
      return
    queue = self.trackers[category].queue
    if not queue.empty():
      # Tracker specific to this category is still processing. Skip tracking objects for this category.
      log.info("Tracker work queue is not empty", category, queue.qsize())
      metrics_attributes = {
        "category": category,
        "reason": "tracker_busy"
      }
      metrics.inc_dropped(metrics_attributes)
      return
    queue.put((new_objects, when, already_tracked_objects, STREAMING_MODE))
    return

  def _updateRefCameraFrameRate(self, ref_camera_frame_rate, category):
    if ref_camera_frame_rate is not None and \
        self.trackers[category].ref_camera_frame_rate != ref_camera_frame_rate:
      self.trackers[category].ref_camera_frame_rate = ref_camera_frame_rate
      self.trackers[category].tracker.update_tracker_params(ref_camera_frame_rate)
    return

  def _createTrackers(self, categories, max_unreliable_time, non_measurement_time_dynamic, non_measurement_time_static, ref_camera_frame_rate):
    """Create a tracker object for each category"""
    with self._lifecycle_lock:
      if self._joined:
        return
      for category in categories:
        if category not in self.trackers:
          kwargs = {'reid_config_data': self.reid_config_data}
          if hasattr(self, 'association_config'):
            kwargs['association_config'] = self.association_config
          if hasattr(self, 'filter_config'):
            kwargs['filter_config'] = self.filter_config
          tracker = self.__class__(
            max_unreliable_time,
            non_measurement_time_dynamic,
            non_measurement_time_static,
            ref_camera_frame_rate,
            **kwargs,
          )
          tracker.uuid_manager.scene_id = self.uuid_manager.scene_id
          tracker.observation_processor = getattr(self, 'observation_processor', None)
          self.trackers[category] = tracker
          tracker.start()
    return

  def updateObjectClasses(self, assets):
    remaining_object_class_names = list(object_classes.keys())
    for asset in assets:
      category = asset['name']

      if category not in object_classes:
        # Create a new subclass for new category
        category_class = MovingObject.createSubclass(category)
        object_classes[category] = {'class': category_class}
      else:
        remaining_object_class_names.remove(category)

      object_classes[category] = {'class': object_classes[category]['class']}
      for key in asset:
        if key == 'name':
          continue
        object_classes[category][key] = asset[key]

    for category in remaining_object_class_names:
      del object_classes[category]
    return

  def trackCategory(self, objects, when, tracks):
    # You must implement in your subclass
    raise NotImplemented
    return

  def trackCategoryBatched(self, objects_per_camera, when, tracks):
    # You must implement in your subclass if batched mode is used
    raise NotImplemented
    return

  def currentObjects(self, category=None):
    categories = []
    if category is None:
      categories.extend(self.trackers.keys())
    else:
      categories.append(category)

    cur_objects = []
    for cat in categories:
      if cat in self.trackers:
        tracker = self.trackers[cat]
        cur_objects.extend(tracker.curObjects)
    if category is None:
      cur_objects = self.groupObjects(cur_objects)
    return cur_objects

  def run(self):
    self.uuid_manager.connectDatabase()
    try:
      self._processQueue()
    finally:
      # join() leaves this to the thread when it outlives the join deadline.
      self.uuid_manager.shutdown()
    return

  def _processQueue(self):
    while True:
      queue_item = self.queue.get()
      try:
        if not self._processItem(queue_item):
          break
      except Exception as err:
        log.error(f"Tracker {self} failed to process a frame: {err}\n{traceback.format_exc()}")
      finally:
        self.queue.task_done()

    return

  def _processItem(self, queue_item):
    """Track one queue item.

    @return  False for the shutdown signal, True otherwise
    """
    # Queue items always have 4 elements: (objects, when, already_tracked_objects, mode)
    if len(queue_item) != 4:
      # Invalid queue item format
      return True

    objects, when, already_tracked_objects, mode = queue_item

    if objects is None:
      log.debug("tracking.Tracking: Received shutdown signal, exiting thread")
      return False

    metrics_attributes = {
      "category": self._metricsCategory(objects, mode),
    }
    with metrics.time_tracking(metrics_attributes):
      if mode == BATCHED_MODE:
        self.trackCategoryBatched(objects, when, already_tracked_objects)
      else:
        self.trackCategory(objects, when, already_tracked_objects)
      # curObjects are the results while all_tracker_objects
      # is used as a working collection inside the thread
      self.curObjects = (self.all_tracker_objects).copy()
    return True

  @staticmethod
  def _metricsCategory(objects, mode):
    if mode == BATCHED_MODE and len(objects) > 0 and len(objects[0]) > 0:
      return objects[0][0].category  # First object in first camera list
    if mode == STREAMING_MODE and len(objects) > 0:
      return objects[0].category
    return "unknown"

  def waitForComplete(self):
    if hasattr(self, 'queue'):
      log.debug(f"Waiting for tracker {self.__str__()} queue to complete. Queue size: {self.queue.qsize()}")
      self.queue.join()
    return

  def _stopFeeders(self, timeout):
    """Hook for subclasses to stop whatever enqueues work for the category threads."""
    return

  def join(self, timeout=JOIN_TIMEOUT_SECS):
    """Stop the category threads and shut down their UUID managers.

    Safe to call more than once. Queued frames are drained first, but the
    whole call is bounded by timeout seconds so a stuck thread cannot block
    the caller. A thread still running at the deadline keeps its UUID manager
    until it exits, then shuts it down itself.
    """
    with self._lifecycle_lock:
      if self._joined:
        return
      self._joined = True
      trackers = list(self.trackers.items())

    log.debug("Joining tracker threads. Trackers count: ", len(trackers))
    try:
      deadline = time.monotonic() + timeout
      self._stopFeeders(timeout)
      running = [(category, tracker) for category, tracker in trackers if tracker.is_alive()]
      for category, tracker in running:
        tracker.queue.put((None, None, None, STREAMING_MODE))
      for category, tracker in running:
        log.debug(f"Joining tracker thread category {category}")
        Thread.join(tracker, max(0.0, deadline - time.monotonic()))
        if tracker.is_alive():
          log.warning(f"Tracker thread category {category} did not stop within {timeout}s")
    finally:
      for category, tracker in trackers:
        if not tracker.is_alive():
          tracker.uuid_manager.shutdown()
      self.uuid_manager.shutdown()
    return

  @staticmethod
  def createObject(sensorType, info, when, sensor, persist_attributes=None):
    if persist_attributes is None:
      persist_attributes = {}
    tracking_radius = DEFAULT_TRACKING_RADIUS
    shift_type = TYPE_1
    project_to_map = False
    rotation_from_velocity = False

    if sensorType in object_classes:
      oclass = object_classes[sensorType]
      mobj = oclass['class'](info, when, sensor)
      if 'model_3d' in oclass:
        mobj.asset_scale = oclass['scale']
      mobj.size = [oclass.get('x_size', DEFAULT_EDGE_LENGTH),
                   oclass.get('y_size', DEFAULT_EDGE_LENGTH),
                   oclass.get('z_size', DEFAULT_EDGE_LENGTH)]
      mobj.buffer_size = [oclass.get('x_buffer_size', 0.0),
                          oclass.get('y_buffer_size', 0.0),
                          oclass.get('z_buffer_size', 0.0)]
      tracking_radius = oclass.get('tracking_radius', tracking_radius)
      project_to_map = oclass.get('project_to_map', project_to_map)
      shift_type = oclass.get('shift_type', shift_type)
      rotation_from_velocity = oclass.get('rotation_from_velocity', rotation_from_velocity)
      mobj.setPersistentAttributes(mobj.metadata, persist_attributes)
    else:
      mobj = MovingObject(info, when, sensor)
      mobj.setPersistentAttributes(mobj.metadata, persist_attributes)

    mobj.project_to_map = project_to_map
    mobj.rotation_from_velocity = rotation_from_velocity
    mobj.shift_type = shift_type

    if tracking_radius > 0:
      mobj.tracking_radius = tracking_radius

    return mobj

  def groupObjects(self, objects):
    ogroups = {}
    for key in self.all_tracker_objects:
      ogroups[key] = []
    for obj in objects:
      if isinstance(obj, MovingObject):
        otype = obj.category
      else:
        otype = obj['category']
      if otype not in ogroups:
        ogroups[otype] = []
      ogroups[otype].append(obj)
    return ogroups
