# SPDX-FileCopyrightText: (C) 2025 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from copy import deepcopy
from typing import Optional

import numpy as np
from scipy.spatial.transform import Rotation

import robot_vision as rv
from scene_common import log
from scene_common.earth_lla import convertLLAToECEF, calculateTRSLocal2LLAFromSurfacePoints
from scene_common.geometry import Point
from scene_common.scene_model import SceneModel
from scene_common.timestamp import get_epoch_time
from scene_common.transform import CameraPose
from scene_common.mesh_util import getMeshAxisAlignedProjectionToXY

from scene_common.camera_registry import CameraRegistry
from scene_common.reid_constants import REID_PROVENANCE_KEY
from controller.pose_adjustment import (PoseAdjustment,
                                        MIN_POSE_CACHE_TTL,
                                        POSE_CACHE_TTL_MULTIPLIER)
from controller import observation_processor
from controller.ilabs_tracking import IntelLabsTracking, normalize_association_config, normalize_filter_config
from controller.ptz import provider as ptz_provider
from controller.time_chunking import TimeChunkedIntelLabsTracking, DEFAULT_CHUNKING_RATE_FPS
from controller.tracking import (MAX_UNRELIABLE_TIME,
                                 NON_MEASUREMENT_TIME_DYNAMIC,
                                 NON_MEASUREMENT_TIME_STATIC,
                                 EFFECTIVE_OBJECT_UPDATE_RATE,
                                 DEFAULT_SUSPENDED_TRACK_TIMEOUT_SECS)

DEBOUNCE_DELAY = 0.5
MIN_FRAMES_FOR_RELIABLE_TRACK = 3


def stripReidProvenance(detections):
  """
  Remove claimed embedding provenance from pixel detections (camera or external).

  Provenance means "another scene vetted this crop with a pixel bbox before forwarding
  it". A detector is judged by the bbox it sends, so honoring such a claim from one
  would only let it skip the quality gate it exists to satisfy.

  @param  detections  List of detection dicts, modified in place
  """
  for detection in detections:
    metadata = detection.get('metadata')
    if isinstance(metadata, dict):
      reid = metadata.get('reid')
      if isinstance(reid, dict):
        reid.pop(REID_PROVENANCE_KEY, None)
  return

class TripwireEvent:
  def __init__(self, object, direction):
    self.object = object
    self.direction = direction
    return

class Scene(SceneModel):
  DEFAULT_TRACKER = "intel_labs"
  available_trackers = {
    'intel_labs': IntelLabsTracking,
    'time_chunked_intel_labs': TimeChunkedIntelLabsTracking,
  }
  # Remove a key here as soon as the Controller starts reading it.
  UNUSED_SCENE_KEYS = ('regions', 'tripwires', 'sensors')

  def __init__(self, name, map_file, scale=None,
               max_unreliable_time = MAX_UNRELIABLE_TIME,
               non_measurement_time_dynamic = NON_MEASUREMENT_TIME_DYNAMIC,
               non_measurement_time_static = NON_MEASUREMENT_TIME_STATIC,
               effective_object_update_rate = EFFECTIVE_OBJECT_UPDATE_RATE,
               time_chunking_enabled = False,
               time_chunking_rate_fps = DEFAULT_CHUNKING_RATE_FPS,
               suspended_track_timeout_secs = DEFAULT_SUSPENDED_TRACK_TIMEOUT_SECS,
               reid_config_data = None,
               pose_adjustment_config_data = None,
               filter_config = None):
    log.info("NEW SCENE", name, map_file, scale, max_unreliable_time,
             non_measurement_time_dynamic, non_measurement_time_static)
    super().__init__(name, map_file, scale)
    self.ref_camera_frame_rate = time_chunking_rate_fps if time_chunking_enabled else effective_object_update_rate
    self.max_unreliable_time = max_unreliable_time
    self.non_measurement_time_dynamic = non_measurement_time_dynamic
    self.non_measurement_time_static = non_measurement_time_static
    self.suspended_track_timeout_secs = suspended_track_timeout_secs
    self.reid_config_data = reid_config_data if reid_config_data else {}
    self.pose_adjustment_config_data = (
      pose_adjustment_config_data if pose_adjustment_config_data else {}
    )

    self.tracker = None
    self.trackerType = None
    self.persist_attributes = {}
    self.association_config = normalize_association_config()
    # Startup-only: the trackers are built from it here, and rebuilt from it when the timing parameters change.
    self.filter_config = normalize_filter_config(filter_config)
    self.time_chunking_rate_fps = time_chunking_rate_fps

    self._setTracker("time_chunked_intel_labs" if time_chunking_enabled else self.DEFAULT_TRACKER)

    self._trs_xyz_to_lla = None
    self._trs_xyz_to_lla_failed = False
    self.use_tracker = True

    self.pose_adjustment = PoseAdjustment.from_env(
      max_entry_age_seconds=self._get_pose_cache_ttl(),
      default_enabled=True,
      pose_adjustment_config_data=self.pose_adjustment_config_data,
    )

    # FIXME - only for backwards compatibility
    self.scale = scale

    return

  def _setTracker(self, trackerType):
    if trackerType not in self.available_trackers:
      log.error("Chosen tracker is not available")
      return
    self.trackerType = trackerType
    log.info("SETTING TRACKER TYPE", trackerType)

    if self.tracker is not None:
      self.tracker.join()

    args = (self.max_unreliable_time,
            self.non_measurement_time_dynamic,
            self.non_measurement_time_static)
    if trackerType == "intel_labs":
      args += (self.ref_camera_frame_rate, self.suspended_track_timeout_secs, self.reid_config_data)
    elif trackerType == "time_chunked_intel_labs":
      args += (self.time_chunking_rate_fps, self.suspended_track_timeout_secs, self.reid_config_data)
    self.tracker = self.available_trackers[self.trackerType](
      *args, association_config=self.association_config, filter_config=self.filter_config)
    self.tracker.uuid_manager.scene_id = self.name
    self._bindObservationProcessor()
    return

  def _bindObservationProcessor(self):
    """Bind experimental observation processor to the tracker once the scene UID is known."""
    chunking_rate_fps = self.time_chunking_rate_fps \
      if getattr(self, 'trackerType', None) == "time_chunked_intel_labs" else None
    self.tracker.observation_processor = observation_processor.for_scene(getattr(self, 'uid', None),
                                                                 chunking_rate_fps)
    return

  def applyAssociationConfig(self, association_config):
    """Apply association settings to the scene and the live tracker hierarchy."""
    self.association_config = normalize_association_config(association_config)
    if self.tracker is not None and hasattr(self.tracker, 'applyAssociationConfig'):
      self.tracker.applyAssociationConfig(self.association_config)
    return

  def _hydrateFromSceneData(self, scene_data, reid_runtime_update=True):
    # Rename must happen before anything below that keys process-wide state
    # (CameraRegistry via updateCameras(), UUIDManager.scene_id via
    # updateTracker()/_setTracker()) off of self.name -- otherwise a rename
    # applied in the same update as a camera/tracker-config change gets
    # recorded under the stale, pre-rename scene name.
    self.name = scene_data['name']

    reid_config_changed = False
    if 'reid_config_data' in scene_data:
      new_reid_config_data = scene_data['reid_config_data']
      reid_config_changed = new_reid_config_data != self.reid_config_data
      if reid_config_changed:
        self.reid_config_data = new_reid_config_data

    self.parent = scene_data.get('parent', None)
    self.cameraPose = None
    if 'transform' in scene_data:
      self.cameraPose = CameraPose(scene_data['transform'], None)
    self.use_tracker = scene_data.get('use_tracker', True)
    self.output_lla = scene_data.get('output_lla', False)
    self.map_corners_lla = scene_data.get('map_corners_lla', None)
    self.retrack = scene_data.get('retrack', True)
    self.persist_attributes = scene_data.get('persist_attributes', {})
    if 'association_config' in scene_data:
      self.applyAssociationConfig(scene_data['association_config'])
    self._updateChildren(scene_data.get('children', []))
    self.updateCameras(scene_data.get('cameras', []))
    # Regions, tripwires, and sensors are owned by the Analytics service;
    # Controller only needs cameras (+ children) for tracking and visibility.

    tracker_config = scene_data.get('tracker_config', None)
    if tracker_config:
      self.updateTracker(tracker_config[0], tracker_config[1], tracker_config[2])

    # Apply ReID config changes in-place to preserve active tracks while
    # updating UUID manager thresholds and timers.
    if reid_runtime_update and reid_config_changed and self.trackerType:
      log.info(f"ReID config changed for scene={self.uid}; updating tracker ReID runtime config")
      self.tracker.updateReidConfig(self.reid_config_data)

    if 'scale' in scene_data:
      self.scale = scene_data['scale']
    if 'regulated_rate' in scene_data:
      self.regulated_rate = scene_data['regulated_rate']
    if 'external_update_rate' in scene_data:
      self.external_update_rate = scene_data['external_update_rate']
    self._invalidate_trs_xyz_to_lla()
    # Access the property to trigger initialization
    _ = self.trs_xyz_to_lla
    return

  def updateScene(self, scene_data):
    self._hydrateFromSceneData(scene_data, reid_runtime_update=True)
    return

  def updateTracker(self, max_unreliable_time, non_measurement_time_dynamic,
                    non_measurement_time_static):
    # Only update tracker if the values have changed to avoid losing tracking data
    if max_unreliable_time != self.max_unreliable_time or \
       non_measurement_time_dynamic != self.non_measurement_time_dynamic or \
       non_measurement_time_static != self.non_measurement_time_static:
      self.max_unreliable_time = max_unreliable_time
      self.non_measurement_time_dynamic = non_measurement_time_dynamic
      self.non_measurement_time_static = non_measurement_time_static
      self._setTracker(self.trackerType)
    if self.pose_adjustment is not None:
      self.pose_adjustment.set_max_entry_age_seconds(self._get_pose_cache_ttl())
    return

  def _get_pose_cache_ttl(self):
    return max(MIN_POSE_CACHE_TTL, self.max_unreliable_time * POSE_CACHE_TTL_MULTIPLIER)

  def createMovingObjectsForDetection(self, detectionType, detections, when, camera):
    objects = []
    scene_map_triangle_mesh = self.map_triangle_mesh
    scene_map_translation = self.mesh_translation
    scene_map_rotation = self.mesh_rotation

    for info in detections:
      try:
        mobj = self.tracker.createObject(
          detectionType, info, when, camera, self.persist_attributes.get(detectionType, {}))
      except (TypeError, ValueError) as exc:
        log.warning("Skipping invalid", detectionType, "detection:", exc)
        continue
      mobj.map_triangle_mesh = scene_map_triangle_mesh
      mobj.map_translation = scene_map_translation
      mobj.map_rotation = scene_map_rotation
      objects.append(mobj)
    return objects

  def processCameraData(self, jdata, when=None, ignoreTimeFlag=False, pose_context=None):
    """Process one camera message.

    @param pose_context  optional PTZProjectionContext; projection uses its per-frame
                         camera (static intrinsics, PoseContext transform) instead of
                         the stored camera pose, which is never modified
    """
    camera_id = jdata['id']
    camera = None

    if not when:
      if ignoreTimeFlag:
        when = get_epoch_time()
      else:
        when = get_epoch_time(jdata['timestamp'])

    observation = self.cameraSnapshot(
      camera_id,
      extrinsics=jdata.get('extrinsics'),
      intrinsics=jdata.get('intrinsics'),
      distortion=jdata.get('distortion'),
      resolution=jdata.get('resolution'),
    )
    if camera_id in observation.cameras:
      camera = observation.cameras[camera_id]
    else:
      log.error("Unknown camera", camera_id, self.cameras)
      return False

    if not hasattr(camera, 'pose'):
      log.info("DISCARDING: camera has no pose")
      return True

    # PTZ per-frame pose takes precedence over the live-extrinsics snapshot.
    message_camera = pose_context.camera if pose_context is not None else camera

    for detection_type, detections in jdata['objects'].items():
      stripReidProvenance(detections)
      self.pose_adjustment.adjust_detections(
        detection_type,
        detections,
        self.name,
        message_camera,
        when,
      )
      # Always unproject pixel boxes with the effective (snapshot/PTZ) optics.
      # MQTT intrinsics update message_camera first; do not skip conversion when
      # the frame also carries intrinsics (handheld/detector optics payloads).
      self.convertPixelBoundingBoxesToMeters(
        detections,
        message_camera.pose.intrinsics.intrinsics,
        message_camera.pose.intrinsics.distortion,
      )
      objects = self.createMovingObjectsForDetection(detection_type, detections, when, message_camera)
      self.finishProcessing(detection_type, when, objects)
    return True

  def convertPixelBoundingBoxesToMeters(self, objects: list[dict], intrinsics_matrix: np.ndarray, distortion_matrix: np.ndarray) -> None:
    """
    Convert pixel bounding boxes to meters for a batch of objects, including nested sub_detections.

    @param objects           List of object dictionaries containing 'bounding_box_px' to be converted
    @param intrinsics_matrix Camera intrinsics matrix as a numpy array
    @param distortion_matrix Distortion coefficients matrix as a numpy array
    """
    if not objects or len(objects) == 0:
      return

    # Collect all bounding boxes that need conversion
    bboxes_to_convert = []
    bbox_mappings = []  # Track which bbox corresponds to which object/sub_detection

    for obj_idx, obj in enumerate(objects):
      # Check main object bounding box
      if 'bounding_box' not in obj and 'bounding_box_px' in obj and obj.get('distance') is None:
        bbox_px = obj['bounding_box_px']
        bboxes_to_convert.append((bbox_px['x'], bbox_px['y'], bbox_px['width'], bbox_px['height']))
        bbox_mappings.append(('main', obj_idx, None, None))

      # Check sub_detections bounding boxes
      for key in obj.get('sub_detections', []):
        for sub_idx, sub_obj in enumerate(obj[key]):
          if 'bounding_box' not in sub_obj and 'bounding_box_px' in sub_obj and sub_obj.get('distance') is None:
            bbox_px = sub_obj['bounding_box_px']
            bboxes_to_convert.append((bbox_px['x'], bbox_px['y'], bbox_px['width'], bbox_px['height']))
            bbox_mappings.append(('sub', obj_idx, key, sub_idx))

    # Convert all bounding boxes in batch if there are any
    if bboxes_to_convert:
      converted_bboxes = rv.tracking.compute_pixels_to_meter_plane_batch(
        bboxes_to_convert, intrinsics_matrix, distortion_matrix
      )

      # Apply converted results back to the objects
      for (bbox_type, obj_idx, key, sub_idx), (agnosticx, agnosticy, agnosticw, agnostich) in zip(bbox_mappings, converted_bboxes):
        converted_bbox = {'x': agnosticx, 'y': agnosticy, 'width': agnosticw, 'height': agnostich}

        if bbox_type == 'main':
          objects[obj_idx]['bounding_box'] = converted_bbox
        elif bbox_type == 'sub':
          objects[obj_idx][key][sub_idx]['bounding_box'] = converted_bbox

    return

  @staticmethod
  def _preferChildTranslation(jdata):
    """Drop lat_long_alt from child observations that also carry a translation.

    A georeferenced child publishes both; the child pose maps the scene-local
    translation, and the ambiguity check would otherwise reject every object.
    """
    objects = jdata['objects']
    if not any('translation' in obj and 'lat_long_alt' in obj for obj in objects):
      return jdata
    return {**jdata, 'objects': [
      {key: value for key, value in obj.items()
       if not (key == 'lat_long_alt' and 'translation' in obj)}
      for obj in objects]}

  def processSceneData(self, jdata, child, cameraPose,
                       detectionType, when=None):
    objects, child_objects = self.createMovingObjectsForSceneData(
      self._preferChildTranslation(jdata), child, cameraPose, detectionType, when)
    # (None, None) => rejected input (e.g. lat_long_alt + translation).
    if objects is None:
      return True
    self.finishProcessing(detectionType, when, objects, child_objects)
    return True

  def createMovingObjectsForSceneData(self, jdata, child, cameraPose,
                                       detectionType, when=None):
    """Create moving objects from already-localized scene/source observations."""

    new = jdata['objects']

    objects = []
    child_objects = []
    for observation in new:
      info = self._sceneObservationToWorld(observation, cameraPose)
      if info is None:
        return None, None

      # Embeddings travel nested under metadata (see detections_builder.prepareObjDict);
      # a top-level 'reid' key is never produced by a child scene and would bypass the
      # provenance the receiving scope relies on, so drop it.
      info.pop('reid', None)

      if not child.retrack and isinstance(info.get('metadata'), dict):
        # retrack=False: the child's own gid/identity resolution is trusted as-is and carried
        # forward via setGID/setPrevious in mergeAlreadyTrackedObjects. These objects never
        # reach uuid_manager.assignID, so a forwarded embedding would be dead weight here.
        info['metadata'].pop('reid', None)
      # retrack=True: leave metadata.reid intact. The parent re-runs its own tracker and
      # UUIDManager over these detections so that observations of one person arriving from
      # several children (and from the parent's own cameras) collapse into a single track.
      # The forwarded embedding is what makes that merge possible, and its provenance says
      # which camera vetted it -- the parent queries with it but never enrolls it, since the
      # originating scene already owns that crop's contribution to the shared database.

      mobj = self.tracker.createObject(detectionType, info, when, child, self.persist_attributes.get(detectionType, {}))
      self._promoteTrustedChildState(mobj, info)
      log.debug("RX SCENE OBJECT",
              "id=%s" % (mobj.oid), mobj.sceneLoc)
      if child.retrack:
        objects.append(mobj)
      else:
        child_objects.append(mobj)

    return objects, child_objects

  @staticmethod
  def _promoteTrustedChildState(mobj, info):
    """Promote child-published fields that prepareObjDict reads from the object attribute.

    retrack=False trusts the child's state, including filter covariances and angular velocity.
    add_uncertainty / add_angular_velocity only emit from the object attribute (not from ``info``),
    so promote them with rotation.
    """
    if 'rotation' in info:
      mobj.rotation = info['rotation']
    if 'angular_velocity' in info:
      mobj.angular_velocity = info['angular_velocity']
    if 'uncertainty' in info:
      mobj.uncertainty = info['uncertainty']

  @staticmethod
  def _sceneObservationToWorld(observation: dict, pose: CameraPose) -> Optional[dict]:
    """Transform an independent observation copy once, including its local orientation."""
    info = deepcopy(observation)
    if 'lat_long_alt' in info:
      if 'translation' in info:
        log.warning("Input data must have only one of 'lat_long_alt' and 'translation'")
        return None
      info['translation'] = convertLLAToECEF(info.pop('lat_long_alt'))
    point = Point(info['translation'])
    # Materialize a length-3 list so callers do not share a numpy view of the
    # homogeneous vector.
    info['translation'] = (pose.pose_mat @ np.hstack([point.asNumpyCartesian, [1]]))[:3].tolist()
    if 'rotation' in info:
      rotation = Rotation.from_matrix(pose.pose_mat[:3, :3]) * Rotation.from_quat(info['rotation'])
      info['rotation'] = rotation.as_quat().tolist()
    return info

  def finishProcessing(self, detectionType, when, objects, already_tracked_objects=[]):
    # Compute camera visibility for both retracked objects (fed into this
    # scene's own tracker) and already-tracked/retrack=False objects (merged
    # in as-is): both are published on this scene's output topics and can be
    # looked up by computeCameraBounds() when visibility_topic is 'regulated',
    # which requires obj.visibility (and therefore obj_dict['visibility']) to
    # be set regardless of which path an object came from.
    self._updateVisible(objects + already_tracked_objects)
    self.tracker.trackObjects(objects, already_tracked_objects, when, [detectionType],
                              self.ref_camera_frame_rate,
                              self.max_unreliable_time,
                              self.non_measurement_time_dynamic,
                              self.non_measurement_time_static,
                              self.use_tracker)
    return

  def _visibilityCameras(self):
    """Cameras with a view region, using the current per-frame pose for PTZ cameras."""
    cameras = []
    for static_camera in self.cameras.values():
      if not hasattr(static_camera, 'pose'):
        continue
      camera = ptz_provider.visibility_camera(static_camera)
      if camera is not None and hasattr(camera.pose, 'regionOfView'):
        cameras.append(camera)
    return cameras

  def visibilityCameraWithID(self, anID):
    """Camera used to project bounds into an image; None when a PTZ camera sees nothing."""
    camera = self.cameraWithID(anID)
    if camera is None or not hasattr(camera, 'pose'):
      return camera
    return ptz_provider.visibility_camera(camera)

  def _updateVisible(self, curObjects):
    """! Update the visibility of objects from cameras in the scene."""
    cameras = self._visibilityCameras()
    for obj in curObjects:
      vis = []
      observation_camera = getattr(obj, 'camera', None)
      for camera in cameras:
        view_camera = camera
        if getattr(observation_camera, 'cameraID', None) == camera.cameraID:
          view_camera = observation_camera
        if hasattr(view_camera, 'pose') and hasattr(view_camera.pose, 'regionOfView') \
           and view_camera.pose.regionOfView.isPointWithin(obj.sceneLoc):
          vis.append(camera.cameraID)
      obj.visibility = vis
    return

  @classmethod
  def deserialize(cls, data):
    tracker_config = data.get('tracker_config', [])
    reid_config_data = data.get('reid_config_data', None)
    pose_adjustment_config_data = data.get('pose_adjustment_config_data', None)
    scale_from_data = data.get('scale', None)
    scene = cls(data['name'], data.get('map', None), scale_from_data,
                *tracker_config,
                reid_config_data=reid_config_data,
                pose_adjustment_config_data=pose_adjustment_config_data,
                filter_config=data.get('filter_config', None))
    scene.uid = data['uid']
    scene._bindObservationProcessor()
    scene.mesh_translation = data.get('mesh_translation', None)
    scene.mesh_rotation = data.get('mesh_rotation', None)
    scene._hydrateFromSceneData(data, reid_runtime_update=False)
    return scene

  def _updateChildren(self, newChildren):
    self.children = [x['name'] for x in newChildren]
    return

  def updateCameras(self, newCameras):
    super().updateCameras(newCameras)
    CameraRegistry.getInstance().updateCameras(self.name, self.cameras.keys())
    return

  @property
  def trs_xyz_to_lla(self) -> Optional[np.ndarray]:
    """
    Get the transformation matrix from TRS (Translation, Rotation, Scale) coordinates to LLA (Latitude, Longitude, Altitude) coordinates.

    The matrix is calculated lazily on first access and cached for subsequent calls.
    Returns None when the geospatial inputs are incomplete or invalid. A computation
    failure is logged once and remembered until the cache is invalidated.
    """
    if (self._trs_xyz_to_lla is None and not self._trs_xyz_to_lla_failed
        and self.output_lla and self.map_corners_lla is not None):
      try:
        mesh_corners_xyz = getMeshAxisAlignedProjectionToXY(self.map_triangle_mesh)
        self._trs_xyz_to_lla = calculateTRSLocal2LLAFromSurfacePoints(mesh_corners_xyz, self.map_corners_lla)
      except (TypeError, ValueError, IndexError) as exc:
        self._trs_xyz_to_lla_failed = True
        log.error("Scene", self.name, "failed to compute LLA transform, map_file:",
                  self.map_file, "error:", exc)
    return self._trs_xyz_to_lla

  def _invalidate_trs_xyz_to_lla(self):
    """
    Invalidate the cached transformation matrix from TRS to LLA coordinates.
    This method should be called when the scene geospatial mapping parameters change.
    """
    self._trs_xyz_to_lla = None
    self._trs_xyz_to_lla_failed = False
    return
