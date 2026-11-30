# SPDX-FileCopyrightText: (C) 2021 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import base64
import binascii
import datetime
import math
import uuid
import warnings
from enum import Enum
from threading import Lock

import cv2
import numpy as np
import open3d as o3d
from scipy.spatial.transform import Rotation

from scene_common.reid_embedding import (
  REID_EMBEDDING_DIMENSIONS_KEY,
  REID_FLOAT_SIZE_BYTES,
  decode_embedding_vector as decodeReIDEmbeddingVector,
  get_embedding_dimensions as _getReIDEmbeddingDimensions,
)
from scene_common.reid_constants import REID_PROVENANCE_KEY
from scene_common.chain_data import ChainData
from scene_common.geometry import DEFAULTZ, Line, Point, Rectangle
from scene_common.options import TYPE_1, TYPE_2
from scene_common.timestamp import get_epoch_time
from scene_common.transform import normalize, rotationToTarget
from scene_common import log

warnings.simplefilter('ignore', np.exceptions.RankWarning)

APRILTAG_HOVER_DISTANCE = 0.5
DEFAULT_EDGE_LENGTH = 1.0
DEFAULT_TRACKING_RADIUS = 2.0
LOCATION_LIMIT = 20
SPEED_THRESHOLD_ON = 1.0
SPEED_THRESHOLD_OFF = 0.5


def _parse_metric_distance(info):
  if 'distance' not in info:
    return None
  distance = info.pop('distance')
  box = info.get('bounding_box', info.get('bounding_box_px'))
  if box is not None and Rectangle(box).is3D:
    return None
  try:
    distance = float(distance)
  except (TypeError, ValueError):
    log.warning("Ignoring invalid detection distance:", distance)
    return None
  if not math.isfinite(distance) or distance <= 0:
    log.warning("Ignoring invalid detection distance:", distance)
    return None
  return distance


def serializeReIDPayload(reid):
  if reid is None:
    return None

  if isinstance(reid, dict):
    serialized = dict(reid)
    embedding_data = serialized.get('embedding_vector', None)
    if embedding_data is None:
      return serialized

    if isinstance(embedding_data, str):
      try:
        if REID_EMBEDDING_DIMENSIONS_KEY not in serialized and 'dimensions' not in serialized:
          vector = base64.b64decode(embedding_data)
          if len(vector) % REID_FLOAT_SIZE_BYTES != 0:
            raise ValueError(
              f"Packed ReID vector size {len(vector)} is not divisible by {REID_FLOAT_SIZE_BYTES}")
          serialized[REID_EMBEDDING_DIMENSIONS_KEY] = len(vector) // REID_FLOAT_SIZE_BYTES
      except (binascii.Error, TypeError, ValueError) as err:
        log.warning(f"Failed to decode ReID embedding vector: {err}. Setting embedding_vector to None.")
        serialized['embedding_vector'] = None
      return serialized

    flat_vector = np.asarray(embedding_data, dtype=np.float32).reshape(-1)
    serialized['embedding_vector'] = base64.b64encode(flat_vector.tobytes()).decode('utf-8')
    serialized[REID_EMBEDDING_DIMENSIONS_KEY] = int(flat_vector.size)
    return serialized

  if isinstance(reid, np.ndarray) or isinstance(reid, list):
    flat_vector = np.asarray(reid, dtype=np.float32).reshape(-1)
    return {
      'embedding_vector': base64.b64encode(flat_vector.tobytes()).decode('utf-8'),
      REID_EMBEDDING_DIMENSIONS_KEY: int(flat_vector.size),
    }

  return reid

class ReidState(Enum):
  """State of ReID query and matching for an object.

  PENDING_COLLECTION: Collecting embeddings, query not yet made
  QUERY_NO_MATCH: Query made but no match found (new object)
  MATCHED: Successfully matched to previous object (reID)
  REID_DISABLED: ReID system is disabled, no query will be made
  """
  PENDING_COLLECTION = "pending_collection"
  QUERY_NO_MATCH = "query_no_match"
  MATCHED = "matched"
  REID_DISABLED = "reid_disabled"

class Chronoloc:
  def __init__(self, point: Point, when: datetime, bounds: Rectangle):
    if not point.is3D:
      point = Point([point.x, point.y, DEFAULTZ])
    self.point = point
    self.when = when
    self.bounds = bounds
    return

class Vector:
  def __init__(self, camera, point, when):
    if not point.is3D:
      point = Point([point.x, point.y, DEFAULTZ])
    self.camera = camera
    self.point = point
    self.last_seen = when
    return

  def __repr__(self):
    origin = None
    if hasattr(self.camera, 'pose'):
      origin = str(self.camera.pose.translation.log)
    return "Vector: %s %s %s" % \
      (origin, str(self.point.log), self.last_seen)

class MovingObject:
  ## Fields that are specific to a single detection:
  # 'tracking_radius', 'camera', 'boundingBox', 'boundingBoxPixels',
  # 'confidence', 'oid', 'reid', 'visibility'

  ## Fields that really are shared across the chain:
  # 'gid', 'frameCount', 'velocity', 'intersected',
  # 'first_seen', 'category'

  gid_counter = 0
  gid_lock = Lock()

  def __init__(self, info, when, camera):
    self.chain_data = None
    self.size = None
    self.buffer_size = None
    self.tracking_radius = DEFAULT_TRACKING_RADIUS
    self.shift_type = TYPE_1
    self.project_to_map = False
    self.map_triangle_mesh = None
    self.map_translation = None
    self.map_rotation = None
    self.rotation_from_velocity = False
    self._rotation_from_velocity_active = False

    self.first_seen = when
    self.last_seen = None
    self.camera = camera
    self.info = info.copy()
    self.metric_distance = _parse_metric_distance(self.info)
    self.depth_expanded_box = False
    self.has_detection_rotation = 'rotation' in self.info
    # True when detection carried camera-frame translation (measured Z), not ground-plane only.
    self.has_measured_z = 'translation' in self.info

    self.category = self.info.get('category', 'object')
    self.boundingBox = None
    if 'bounding_box_px' in self.info:
      self.boundingBoxPixels = Rectangle(self.info['bounding_box_px'])
      self.info.pop('bounding_box_px')
      if not 'bounding_box' in self.info:
        # Sensor-plane depth scales the normalized box, which places an
        # off-axis object at the correct lateral offset without a radial fix-up.
        agnostic = self.camera.pose.intrinsics.mapPixelToNormalizedImagePlane(
          self.boundingBoxPixels, self.metric_distance)
        self.boundingBox = agnostic
        self.depth_expanded_box = (
          self.metric_distance is not None and not self.boundingBoxPixels.is3D)
    if 'bounding_box' in self.info:
      self.boundingBox = self._normalized_box_at_depth(self.info.pop('bounding_box'))
    self.confidence = self.info['confidence'] if 'confidence' in self.info else None
    self.oid = self.info['id']
    self.info.pop('id')
    self.gid = None
    self.frameCount = 1
    self.velocity = None
    self.angular_velocity = None
    self.location = None
    self.rotation = np.array([0, 0, 0, 1]).tolist()
    self.intersected = False
    self.reid = {}  # Initialize reid as empty dict
    self.reid_provenance = None  # Origin of a reid embedding forwarded from another scope
    self.metadata = {}  # Initialize metadata as empty dict
    self.reid_state = ReidState.PENDING_COLLECTION  # Track reID state
    self.similarity = None  # Similarity score from last reID match
    self.previous_ids_chain = []  # Track object ID history: [{'id': gid, 'timestamp': ts, 'similarity_score': score}, ...]
    # Extract reid from metadata if present and preserve metadata attribute
    metadata_from_info = self.info.get('metadata', {})
    if metadata_from_info and isinstance(metadata_from_info, dict):
      self.metadata = metadata_from_info  # Store metadata on the object
      reid = metadata_from_info.get('reid', None)
      if reid is not None:
        self._decodeReIDVector(reid)
      self.info.pop('metadata', None)  # Remove metadata from info to avoid duplication
    else:
      log.debug(f"MovingObject.__init__: No metadata in info dict")
    return

  def _normalized_box_at_depth(self, data):
    box = Rectangle(data)
    depth = self.metric_distance
    if depth is None or box.origin.is3D:
      return box
    self.depth_expanded_box = True
    return Rectangle(
      origin=Point(box.origin.x * depth, box.origin.y * depth, depth),
      opposite=Point(box.opposite.x * depth, box.opposite.y * depth, depth))

  def _decodeReIDVector(self, reid):
    """
    Decode reid embedding from either the new dict format or legacy formats.
    New format: dict with 'embedding_vector' (base64 or list) and 'model_name'
    Legacy format: base64-encoded string or direct list of floats

    Provenance, when present, is kept apart from the embedding itself: it describes
    where the embedding came from rather than what it contains, and downstream ReID
    gating consults it directly.

    @param  reid  The reid data in one of the supported formats
    """
    try:
      self.reid = {}
      self.reid_provenance = None

      # Handle new format: dict with embedding_vector and model_name
      if isinstance(reid, dict) and 'embedding_vector' in reid:
        embedding_data = reid['embedding_vector']
        self.reid.update({k: v for k, v in reid.items()
                          if k not in ('embedding_vector', REID_PROVENANCE_KEY)})
        provenance = reid.get(REID_PROVENANCE_KEY)
        if isinstance(provenance, dict):
          self.reid_provenance = dict(provenance)
        embedding_dimensions = _getReIDEmbeddingDimensions(reid)
      else:
        embedding_data = reid
        embedding_dimensions = None

      # Process the embedding data
      self.reid['embedding_vector'] = decodeReIDEmbeddingVector(embedding_data, embedding_dimensions)

      # Clean up info dict
      self.info.pop('reid', None)
    except (TypeError, ValueError, binascii.Error):
      self.reid['embedding_vector'] = None
    return

  def setPersistentAttributes(self, info, persist_attributes):
    """
    Extract and store persistent attributes from detection metadata.
    Stores the complete metadata structure including value, model_name, and confidence.

    @param  info                Detection metadata dictionary containing attributes
    @param  persist_attributes  List of attributes to persist (may include sub-attributes)
    """
    if self.chain_data is None:
      self.chain_data = ChainData(regions={}, publishedLocations=[], persist={})
    for attribute in persist_attributes:
      attr, sub_attrs = (list(attribute.items())[0] if isinstance(attribute, dict) else (attribute, None))
      if attr in info:
        # Handle both new metadata format (dict) and legacy format (list/scalar)
        if isinstance(info[attr], list) and info[attr]:
          result = info[attr][0]
        else:
          result = info[attr]

        self.chain_data.persist.setdefault(attr, {})
        if sub_attrs:
          # For sub-attributes, extract from the result dict if it has that structure
          for sub_attr in sub_attrs.split(','):
            if isinstance(result, dict) and sub_attr in result:
              self.chain_data.persist[attr][sub_attr] = result[sub_attr]
        else:
          # Store the entire result (which may be a dict with value, model_name, confidence)
          self.chain_data.persist[attr] = result
    return

  def setGID(self, gid):
    if self.chain_data is None:
      self.chain_data = ChainData(regions={}, publishedLocations=[], persist={})
    self.gid = gid
    self.first_seen = self.when
    return

  def setPrevious(self, otherObj):
    # log.debug("MATCHED", self.__class__.__name__,
    #     "id=%i/%i:%i" % (otherObj.gid, otherObj.oid, self.oid),
    #     otherObj.sceneLoc, self.sceneLoc)
    self.location = [self.location[0]] + otherObj.location[:LOCATION_LIMIT - 1]

    persistent_attributes = dict(otherObj.chain_data.persist) if otherObj.chain_data else {}
    self_persist = self.chain_data.persist if self.chain_data else {}
    for attr, new_value in self_persist.items():
      old_value = persistent_attributes.get(attr, None)
      if isinstance(new_value, dict) and isinstance(old_value, dict):
        new_value.update({k: v for k, v in old_value.items() if v is not None})
      if new_value is not None:
        persistent_attributes[attr] = new_value

    self.chain_data = otherObj.chain_data
    self.chain_data.persist = persistent_attributes

    # FIXME - should these fields be part of chain_data?
    self.gid = otherObj.gid
    self.first_seen = otherObj.first_seen
    self.frameCount = otherObj.frameCount + 1
    if self.rotation_from_velocity and not self.has_detection_rotation:
      self.rotation = list(otherObj.rotation)
    self._rotation_from_velocity_active = otherObj._rotation_from_velocity_active
    self.reid_state = otherObj.reid_state
    self.similarity = otherObj.similarity
    self.previous_ids_chain = otherObj.get_previous_ids()

    del self.chain_data.publishedLocations[LOCATION_LIMIT:]

    return

  def inferRotationFromVelocity(self):
    if not self.has_detection_rotation and self.rotation_from_velocity and self.velocity:
      speed = np.linalg.norm([self.velocity.x, self.velocity.y, self.velocity.z])
      if self._rotation_from_velocity_active:
        self._rotation_from_velocity_active = speed > SPEED_THRESHOLD_OFF
      else:
        self._rotation_from_velocity_active = speed > SPEED_THRESHOLD_ON

      if self._rotation_from_velocity_active:
        velocity = np.array([self.velocity.x, self.velocity.y, self.velocity.z])
        velocity = normalize(velocity)
        direction = np.array([1, 0, 0])
        self.rotation = rotationToTarget(direction, velocity).as_quat().tolist()
    else:
      self._rotation_from_velocity_active = False
    return

  @property
  def camLoc(self):
    """Object location in camera coordinate system"""
    bounds = self.boundingBox
    if self.depth_expanded_box:
      return Point(bounds.x + bounds.width / 2, bounds.y + bounds.height / 2, bounds.origin.z)
    if self.shift_type == TYPE_2:
      if not hasattr(self, 'baseAngle'):
        self._projectBounds()
      return Point(bounds.x + bounds.width / 2,
                 bounds.y + bounds.height - (bounds.height / 2) * (self.baseAngle / 90))
    else:
      pt = Point(bounds.x + bounds.width / 2, bounds.y2)
      if bounds.origin.is3D:
        pt = Point(pt.x, pt.y, bounds.origin.z)
    return pt

  def mapObjectDetectionToWorld(self, info, when, camera):
    """Maps detected object pose to world coordinate system"""
    if info is not None and 'size' in info:
      self.size = info['size']
    if info is not None and 'translation' in info:
      self.orig_point = Point(info['translation'])
      if camera and hasattr(camera, 'pose'):
        if 'rotation' in info:
          if self.project_to_map:
            info['translation'], info['rotation'] = camera.pose.projectToMap(info['translation'],
                                                                        info['rotation'],
                                                                        self.map_triangle_mesh.clone(),
                                                                        o3d.core.Tensor(self.map_translation, dtype=o3d.core.Dtype.Float32),
                                                                        o3d.geometry.get_rotation_matrix_from_xyz(self.map_rotation))
          rotation_as_matrix = Rotation.from_quat(np.array(info['rotation'])).as_matrix()
          info['rotation'] = list(Rotation.from_matrix(np.matmul(
                                      camera.pose.pose_mat[:3,:3],
                                      rotation_as_matrix)).as_quat())
          self.rotation = info['rotation']
        self.orig_point = camera.pose.cameraPointToWorldPoint(Point(info['translation']))
    else:
      if camera and hasattr(camera, 'pose'):
        cam_loc = self.camLoc
        self.orig_point = camera.pose.cameraPointToWorldPoint(cam_loc)
        half_extent = np.mean([self.size[0], self.size[1]]) / 2
        if self.depth_expanded_box:
          self.orig_point = self._depth_box_bottom_center(
            self.orig_point, camera.pose.translation, half_extent)
        elif not cam_loc.is3D:
          line1 = Line(camera.pose.translation, self.orig_point)
          line2 = Line(self.orig_point, Point(half_extent, line1.angle, 0, polar=True), relative=True)
          self.orig_point = line2.end
    self.location = [Chronoloc(self.orig_point, when, self.boundingBox)]
    self.vectors = [Vector(camera, self.orig_point, when)]
    if getattr(self, 'buffer_size', None) is not None:
      self.size = [x + y for x, y in zip(self.size, self.buffer_size)]
    return

  def _depth_box_bottom_center(self, center, camera_position, half_extent):
    # Depth measures the nearest face; scene location is the cuboid's bottom centre.
    ray = center - camera_position
    ray_len = ray.length
    if ray_len > 1e-9:
      center = center + Point(ray.x / ray_len * half_extent,
                              ray.y / ray_len * half_extent,
                              ray.z / ray_len * half_extent)
    return Point(center.x, center.y, center.z - self.size[2] / 2)

  @property
  def sceneLoc(self):
    """Object location in world coordinate system"""
    if self.intersected:
      return self.adjusted[1]
    if not hasattr(self, 'location') or not self.location:
      self._projectBounds()
      self.mapObjectDetectionToWorld(self.info, self.first_seen, self.camera)
    return self.location[0].point

  def _projectBounds(self):
    if hasattr(self.camera, "pose") and self.boundingBox:
      if self.depth_expanded_box:
        # Convert camera-frame edges to world lengths, without an AABB rotation.
        scale = np.linalg.norm(self.camera.pose.pose_mat[:3, :3], axis=0)
        width = self.boundingBox.width * scale[0]
        height = self.boundingBox.height * scale[1]
        self.bbMeters = Rectangle(origin=Point(0, 0), size=(width, height))
        self.bbShadow = None
        self.baseAngle = 0.0
      else:
        self.bbMeters, self.bbShadow, self.baseAngle = \
          self.camera.pose.projectBounds(self.boundingBox)
      if self.size is None:
        self.size = [self.bbMeters.width, self.bbMeters.width, self.bbMeters.height]
        if self.depth_expanded_box:
          # The upright cuboid uses optical z for depth and sensor y for height.
          self.size[1] = self.boundingBox.width * scale[2]
    return

  @property
  def when(self):
    return self.location[0].when

  def save_previous_object_id(self, previous_id, similarity_score=None, timestamp=None):
    """Save the previous object ID for post-mortem analysis.

    @param previous_id: The previous global ID assigned to this object
    @param similarity_score: Similarity score from reID matching (if matched), or None if new object
    @param timestamp: When the change occurred (epoch time), defaults to current time
    """
    try:
      uuid.UUID(previous_id)
    except (TypeError, ValueError, AttributeError) as err:
      raise ValueError("previous_id must be a valid UUID") from err

    if timestamp is None:
      timestamp = get_epoch_time()

    self.previous_ids_chain.append({
      'id': previous_id,
      'timestamp': timestamp,
      'similarity_score': similarity_score
    })
    log.debug(f"MovingObject.save_previous_object_id: rv_id={getattr(self, 'rv_id', 'unknown')}, "
              f"previous_id={previous_id}, similarity={similarity_score}, state={self.reid_state.value}")

  def is_reidentified(self):
    """Check if this object resulted from successful reID matching.

    @return: True if object was matched to a previous object, False otherwise
    """
    return self.reid_state == ReidState.MATCHED

  def get_previous_ids(self):
    """Get chain of previous IDs for this object.

    @return: List of dicts with 'id', 'timestamp', 'similarity_score' for post-mortem analysis
    """
    return self.previous_ids_chain.copy()

  def __repr__(self):
    return "%s: %s/%s %s %s vectors: %s" % \
      (self.__class__.__name__,
       str(self.gid), self.oid,
       str(self.sceneLoc.log),
       str(self.location[1].point.log) if len(self.location) > 1 else None,
       str(self.vectors))

  @classmethod
  def createSubclass(cls, subclassName, methods=None, additionalAttributes=None):
    """ Dynamically creates a subclass with specified methods and additional attributes.
    @param    subclassName              The name of the new subclass.
    @param    methods                   A dictionary of methods to add to the subclass.
    @param    additionalAttributes     A dictionary of additional attributes for the subclass.
    @returns  class                     The dynamically created subclass.
    """

    classDict = {'baseClass': cls}
    classDict.update('')
    if methods:
      classDict.update(methods)

    newClass = type(subclassName, (cls,), classDict)
    def custom_init(self, *args, **kwargs):
      cls.__init__(self, *args, **kwargs)
      if additionalAttributes:
        classDict.update(additionalAttributes)

    setattr(newClass, '__init__', custom_init)
    return newClass

  ### Below section is for methods that support native tracker or tracker debugger
  def displayIntersections(self, img, ms, pad):
    # for o1 in range(len(self.vectors) - 1):
    #   org1 = self.vectors[o1]
    #   pt = org1.point
    #   l1 = (org1.camera.pose.translation, pt)
    #   for o2 in range(o1 + 1, len(self.vectors)):
    #     org2 = self.vectors[o2]
    #     pt = org2.point
    #     l2 = (org2.camera.pose.translation, pt)
    #     point = scenescape.intPoint(scenescape.lineIntersection(l1, l2))
    #     cv2.line(img, (point[0] - 5, point[1]), (point[0] + 5, point[1]), (128,128,128), 2)
    #     cv2.line(img, (point[0], point[1] - 5), (point[0], point[1] + 5), (128,128,128), 2)
    #     label = "%i" % (self.gid)
    #     cv2.putText(img, label, point, cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0,0,0), 3)
    #     cv2.putText(img, label, point, cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255,255,255), 1)
    for org in self.vectors:
      pt1 = ms(pad, org.camera.pose.translation)
      pt2 = ms(pad, org.point)
      point = Point((pt1.x + (pt2.x - pt1.x) / 2, pt1.y + (pt2.y - pt1.y) / 2))
      label = "%i %0.3f,%0.3f" % (self.gid, org.point.x, org.point.y)
      cv2.putText(img, label, point.cv, cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0,0,0), 3)
      cv2.putText(img, label, point.cv, cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255,255,255), 1)
    return

  def dump(self):
    dd = {
      'category': self.category,
      'bounding_box': self.boundingBox.asDict,
      'gid': self.gid,
      'frame_count': self.frameCount,
      'reid': serializeReIDPayload(self.reid),
      'first_seen': self.first_seen,
      'location': [{'point': (v.point.x, v.point.y, v.point.z),
                    'timestamp': v.when,
                    'bounding_box': v.bounds.asDict} for v in self.location],
      'vectors': [{'camera': v.camera.cameraID,
                   'point': (v.point.x, v.point.y, v.point.z),
                   'timestamp': v.last_seen} for v in self.vectors],
      'intersected': self.intersected,
      'scene_loc': self.sceneLoc.asNumpyCartesian.tolist(),
    }
    if self.intersected:
      dd['adjusted'] = {'gid': self.adjusted[0],
                        'point': (self.adjusted[1].x, self.adjusted[1].y, self.adjusted[1].z)}
    return dd

  def load(self, info, scene):
    self.category = info['category']
    self.boundingBox = Rectangle(info['bounding_box'])
    self.gid = info['gid']
    self.frameCount = info['frame_count']
    self.reid = info['reid']
    if self.reid is not None:
      self._decodeReIDVector(self.reid)
    self.first_seen = info['first_seen']
    self.location = [Chronoloc(Point(v['point']), v['timestamp'], Rectangle(v['bounding_box']))
                     for v in info['location']]
    self.vectors = [Vector(scene.cameras[v['camera']], Point(v['point']), v['timestamp'])
                    for v in info['vectors']]
    if 'intersected' in info:
      self.intersected = info['intersected']
      if self.intersected:
        self.adjusted = [info['adjusted']['gid'], Point(info['adjusted']['point'])]
        if not self.adjusted[1].is3D:
          self.adjusted[1] = Point([self.adjusted[1].x, self.adjusted[1].y, DEFAULTZ])
    return

class ATagObject(MovingObject):
  def __init__(self, info, when, sensor):
    super().__init__(info, when, sensor)

    self.tag_id = "%s-%s-%s" % (info['category'], info['tag_family'], info['tag_id'])
    return

  def mapObjectDetectionToWorld(self, info, when, sensor):
    super().mapObjectDetectionToWorld(info, when, sensor)

    if not hasattr(sensor, 'pose'):
      return

    # Do the math to make the tag hover above the floor at hover_dist
    hover_dist = APRILTAG_HOVER_DISTANCE # Tag is this many meters above the floor

    # Scale the triangle down to a Z of hover_dist to find point above floor
    pt = sensor.pose.translation - self.orig_point
    if not pt.z == 0:
      pt = Point(hover_dist * pt.x / pt.z, hover_dist * pt.y / pt.z, hover_dist * pt.z / pt.z)
      pt = pt + self.orig_point
      self.orig_point = pt

    bbox = getattr(self, "boundingBox", None)
    self.location = [Chronoloc(self.orig_point, when, bbox)]
    self.vectors = [Vector(sensor, self.orig_point, when)]
    return

  def __repr__(self):
    rep = super().__repr__()
    rep += " %s" % (self.tag_id)
    return rep
