# SPDX-FileCopyrightText: (C) 2023 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from collections import OrderedDict
from collections.abc import Mapping
import math
import json
import logging
import os
import tempfile
from uuid import UUID

import cv2
from django.contrib.auth import authenticate
from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError as DjangoValidationError
from django.conf import settings
from django.core.files import File
from django.db import transaction

from rest_framework import serializers
from rest_framework.exceptions import NotFound
from rest_framework.authtoken.models import Token
from scipy.spatial.transform import Rotation

from manager.validators import camera_id_topic_error, validate_scene_name
from manager.models import Asset3D, Cam, ChildScene, Region, RegionPoint, Scene, \
  SingletonAreaPoint, SingletonSensor, Tripwire, TripwirePoint, PubSubACL, \
  RegionOccupancyThreshold, SingletonScalarThreshold, CalibrationMarker, SceneImport, \
  sendUpdateCommand
from manager.validators import validate_camerachain
from manager.pipeline_runtime import reconcile_camera_pipeline
from manager.ptz_calibration import PTZCalibrationError, validate_ptz_calibration
from scene_common.options import *
from scene_common.timestamp import DATETIME_FORMAT
from scene_common.transform import CameraPose, CameraIntrinsics
from scene_common.cam_fields import CAM_SERIALIZER_FIELDS
from manager.geospatial_child_link import (
    apply_geospatial_pose,
    compute_pose_for_scenes,
    pose_to_child_fields,
    request_has_explicit_transform,
    scene_local_xyz_corners,
    scenes_are_georeferenced,
)
from scene_common import log
from scene_common.geospatial_hierarchy import GeospatialHierarchyError


logger = logging.getLogger(__name__)

# Cam.width/height are IntegerFields, keep values within the database integer range.
MAX_RESOLUTION = 2**31 - 1


class CustomAuthTokenSerializer(serializers.Serializer):
  username = serializers.CharField(max_length=150)
  password = serializers.CharField(max_length=150)

  def validate(self, data):
    username = data.get('username')
    password = data.get('password')

    if len(username) > 150 or len(password) > 150:
      raise serializers.ValidationError("Username/Password must be 150 characters or fewer.")
    else:
      user = authenticate(request=self.context.get('request'), username=username, password=password)
      if user:
        token, _ = Token.objects.get_or_create(user=user)
        data['user'] = user
        data['token'] = token.key
        return data
      else:
        raise serializers.ValidationError("Incorrect Username/Password. ")
    return

def _request_is_superuser(serializer) -> bool:
  request = serializer.context.get("request") if serializer.context else None
  user = getattr(request, "user", None) if request is not None else None
  return bool(user and getattr(user, "is_superuser", False))


class NonNullSerializer(serializers.ModelSerializer):
  def to_representation(self, instance):
    result = super().to_representation(instance)
    return OrderedDict([(key, result[key]) for key in result
                        if (result[key] is not None and
                            not isinstance(result[key], list)
                            and not isinstance(result[key], tuple)) or result[key]])

def _validate_scene_exists(data):
  scene = data.get('scene')
  if scene is not None:
    scene_pk = scene.get('pk') if isinstance(scene, dict) else scene
    if scene_pk and not Scene.objects.filter(pk=scene_pk).exists():
      raise serializers.ValidationError({"scene": "Scene with given UUID does not exist."})

def _is_number(value):
  if isinstance(value, bool):
    return False
  try:
    return math.isfinite(float(value))
  except (TypeError, ValueError, OverflowError):
    return False

def _parse_number_string(value):
  """Parse a numeric list written as text, including NumPy's default repr."""
  text = value.strip()
  if not text or len(text) > 100000:
    return None
  if text[0] in '[(' and text[-1] in '])':
    try:
      parsed = json.loads(text)
    except (json.JSONDecodeError, RecursionError):
      parsed = None
    if isinstance(parsed, list):
      return parsed
    text = text[1:-1].strip()
  if not text:
    return None
  return [part for part in text.replace(',', ' ').split() if part]

def _coerce_number_sequence(value):
  """Return list-like input, or None when value cannot be a number list."""
  if isinstance(value, str):
    return _parse_number_string(value)
  if isinstance(value, (list, tuple)):
    return value
  if isinstance(value, Mapping) or isinstance(value, (bytes, bytearray)):
    return None
  if hasattr(value, 'tolist'):
    converted = value.tolist()
    return converted if isinstance(converted, list) else None
  return None

def _number_list(value, field, lengths=None):
  """Return value as a list of floats or raise a ValidationError for field."""
  sequence = _coerce_number_sequence(value)
  if sequence is None or not all(_is_number(item) for item in sequence) \
     or (lengths is not None and len(sequence) not in lengths):
    count = " or ".join(str(n) for n in lengths) + " " if lengths else ""
    raise serializers.ValidationError({field: f"must be a list of {count}numbers"})
  return [float(item) for item in sequence]

def _normalized_rotation(transform_type, rotation):
  if transform_type != QUATERNION:
    return rotation, transform_type
  try:
    euler = Rotation.from_quat(rotation).as_euler('XYZ', degrees=True).tolist()
  except ValueError:
    raise serializers.ValidationError({'rotation': "invalid quaternion"})
  return euler, EULER

class CenterSerializerField(serializers.DictField):
  def to_representation(self, obj):
    if hasattr(obj, 'map_x') and hasattr(obj, 'map_y') \
       and obj.map_x is not None and obj.map_y is not None:
      return [obj.map_x, obj.map_y]
    return None

  def to_internal_value(self, data):
    if data is not None:
      data = _number_list(data, 'center', (2,))
    return {'center': data}

class PointsSerializerField(serializers.DictField):
  def to_representation(self, obj):
    points = []
    for point in obj.all().order_by('sequence', 'id'):
      points.append((point.x, point.y))
    return points

  def to_internal_value(self, data):
    if not isinstance(data, list):
      raise serializers.ValidationError("Points must be a list.")
    for i, point in enumerate(data):
      if not isinstance(point, (list, tuple)) or len(point) != 2 \
         or not all(_is_number(coord) for coord in point):
        raise serializers.ValidationError(
          f"Each point must be a list of 2 numbers, got {point} at index {i}.")
    return data

  @staticmethod
  def link_points(instance, points):
    instance.points.all().delete()
    for idx, point in enumerate(points):
      if isinstance(instance, Tripwire):
        TripwirePoint.objects.create(tripwire=instance, sequence=idx+1,
                                        x=point[0], y=point[1])
      elif isinstance(instance, Region):
        RegionPoint.objects.create(region=instance, sequence=idx+1,
                                        x=point[0], y=point[1])
      else:
        SingletonAreaPoint.objects.create(singleton=instance, sequence=idx+1,
                                        x=point[0], y=point[1])
    return

class ResolutionSerializerField(serializers.DictField):
  def to_representation(self, obj):
    if hasattr(obj, 'width') and hasattr(obj, 'height') \
       and obj.width is not None and obj.height is not None:
      return [obj.width, obj.height]
    return None

  def to_internal_value(self, data):
    if isinstance(data, (list, tuple)):
      return {'width': data[0], 'height': data[1]}
    return None

class RegionOccupancyThresholdSerializer(serializers.ModelSerializer):
  sectors = serializers.JSONField()
  range_max = serializers.IntegerField()

  @staticmethod
  def validateColorRanges(value):
    if not isinstance(value, dict):
      raise serializers.ValidationError("Invalid JSON format")
    if 'sectors' not in value:
      raise serializers.ValidationError("Missing sectors field")
    if 'range_max' not in value:
      raise serializers.ValidationError("Missing range_max field")
    if not isinstance(value['sectors'], list):
      raise serializers.ValidationError("Invalid sectors value")
    for sector in value['sectors']:
      if not isinstance(sector, dict):
        raise serializers.ValidationError("Invalid sector value")
      if 'color' not in sector:
        raise serializers.ValidationError("Missing color field")
      elif sector['color'] not in ['green', 'yellow', 'red']:
        raise serializers.ValidationError("Invalid color value")
      if 'color_min' not in sector:
        raise serializers.ValidationError("Missing color_min field")
    return value

  def create_update(self, validated_data, instance=None):
    is_update = instance is not None
    if not is_update:
      instance = super().create(validated_data)
    else:
      super().update(instance, validated_data)
    return instance

  def create(self, validated_data):
    return self.create_update(validated_data)

  def update(self, instance, validated_data):
    return self.create_update(validated_data, instance)

  @staticmethod
  def linkRegionOccupancyThreshold(instance, color_range):
    RegionOccupancyThreshold.objects.update_or_create(
      region=instance,
      defaults={'sectors': color_range['sectors'], 'range_max': color_range['range_max']}
    )
    instance.__dict__.pop('roi_occupancy_threshold', None)
    return

  class Meta:
    model = RegionOccupancyThreshold
    fields = ['sectors', 'range_max']

class SingletonScalarThresholdSerializer(RegionOccupancyThresholdSerializer):

  class Meta:
    model = SingletonScalarThreshold
    fields = ['sectors', 'range_max']

  @staticmethod
  def linkSingletonScalarThreshold(instance, color_range):
    SingletonScalarThreshold.objects.update_or_create(
      singleton=instance,
      defaults={'sectors': color_range['sectors'], 'range_max': color_range['range_max']}
    )
    instance.__dict__.pop('singleton_scalar_threshold', None)
    return

class SingletonSerializer(NonNullSerializer):
  name = serializers.CharField(max_length=150)
  id = serializers.IntegerField(source="pk", read_only=True)
  uid = serializers.CharField(source="sensor_id", read_only=True)
  scene = serializers.CharField(source='scene.pk', allow_null=True, required=False)
  center = CenterSerializerField(source='*', required=False)
  points = PointsSerializerField(required=False)
  translation = serializers.SerializerMethodField('get_translation')
  color_ranges = SingletonScalarThresholdSerializer(source='singleton_scalar_threshold', required=False)

  def get_translation(self, obj):
    return [obj.map_x, obj.map_y, 0.0]

  def validate(self, data):
    area = data.get('area')
    name = data.get('name')
    qs = SingletonSensor.objects.filter(name=name)

    if self.instance:
      qs = qs.exclude(pk=self.instance.pk)

    if qs.exists():
      sensor = qs.first()
      if hasattr(sensor, 'scene') and sensor.scene is not None:
        raise serializers.ValidationError(f"A sensor with the name '{name}' already exists.")
      else:
        raise serializers.ValidationError(f"orphaned sensor with the name '{name}' already exists.")

    if area is not None and area not in [x[0] for x in AREA_CHOICES]:
      raise serializers.ValidationError({"area": "invalid area: \"" + str(area) + "\""})
    required = None
    if area == "circle":
      required = ['radius', 'center']
    elif area == "poly":
      required = ['points']
    if required:
      for field in required:
        val = data.get(field)
        if val is None:
          raise serializers.ValidationError({field: "required"})
    _validate_scene_exists(data)
    if 'singleton_scalar_threshold' in data:
      SingletonScalarThresholdSerializer.validateColorRanges(data['singleton_scalar_threshold'])
    return data

  def create_update(self, validated_data, instance=None):
    is_update = instance is not None
    visibility_only = is_update and set(validated_data) == {'visible'}

    scene_uid = validated_data.pop('scene', None)
    if scene_uid is not None:
      validated_data['scene_id'] = scene_uid['pk']
    center = validated_data.pop('center', None)
    if center is not None:
      validated_data['map_x'] = center[0]
      validated_data['map_y'] = center[1]
    validated_data['type'] = "generic"
    points = validated_data.pop('points', None)
    color_ranges = validated_data.pop('singleton_scalar_threshold', None)

    if not is_update:
      sensor_id = validated_data.get('sensor_id', None)
      if sensor_id is None:
        sensor_id = validated_data.get('name')
        sensor_id.replace(" ", "_")
        validated_data['sensor_id'] = sensor_id
      instance = super().create(validated_data)
    else:
      super().update(instance, validated_data)

    if points:
      PointsSerializerField.link_points(instance, points)

    if color_ranges:
      SingletonScalarThresholdSerializer.linkSingletonScalarThreshold(instance, color_ranges)

    if not visibility_only:
      instance.notifydbupdate()
    return instance

  def create(self, validated_data):
    return self.create_update(validated_data)

  def update(self, instance, validated_data):
    return self.create_update(validated_data, instance)

  class Meta:
    model = SingletonSensor
    fields = ['id', 'uid', 'scene', 'sensor_id', 'name', 'area', 'points', 'radius',
              'center', 'translation', 'singleton_type', 'color_ranges', 'visible']

class CamSerializer(NonNullSerializer):
  # Source / pipeline strings often embed credentials; hide from non-admins.
  _SENSITIVE_READ_FIELDS = ("command", "camerachain", "camera_pipeline")

  name = serializers.CharField(max_length=150)
  id = serializers.IntegerField(source="pk", read_only=True)
  sensor_id = serializers.CharField(write_only=True, required=False, max_length=20)
  uid = serializers.CharField(source="sensor_id", read_only=True)
  calibration_origin = serializers.CharField(required=False, allow_blank=True)
  pose_provenance = serializers.SerializerMethodField('get_pose_provenance')
  intrinsics = serializers.SerializerMethodField('get_intrinsics')
  distortion = serializers.SerializerMethodField('get_distortion')
  translation = serializers.SerializerMethodField('get_translation')
  rotation = serializers.SerializerMethodField('get_rotation')
  pose_matrix = serializers.SerializerMethodField('get_pose_matrix')
  scale = serializers.SerializerMethodField('get_scale')
  resolution = serializers.SerializerMethodField('get_resolution')
  transforms = serializers.SerializerMethodField('get_transform')
  scene = serializers.CharField(source="scene.pk", allow_null=True, required=False)
  transform_type = serializers.SerializerMethodField('get_transform_type')
  ptz_calibration = serializers.JSONField(required=False, allow_null=True)

  def to_representation(self, instance):
    data = super().to_representation(instance)
    if not _request_is_superuser(self):
      for key in self._SENSITIVE_READ_FIELDS:
        data.pop(key, None)
    return data

  @staticmethod
  def camera_id_topic_error(value):
    return camera_id_topic_error(value)

  def validate_sensor_id(self, value):
    # Match CamUpdateForm: MQTT topic-segment rules only apply under MLOps Flow.
    if settings.ENABLE_MLOPS_FLOW:
      error = self.camera_id_topic_error(value)
      if error:
        raise serializers.ValidationError(error)
    return value

  def validate_ptz_calibration(self, value):
    if value is None:
      return None
    try:
      return validate_ptz_calibration(
        value, getattr(settings, 'PTZ_CALIBRATION_RESIDUAL_THRESHOLD_PX', None))
    except PTZCalibrationError as error:
      raise serializers.ValidationError(f"{error.path}: {error.code}", code=error.code)

  def to_internal_value(self, data):
    if not isinstance(data, Mapping):
      message = self.error_messages['invalid'].format(datatype=type(data).__name__)
      raise serializers.ValidationError({'non_field_errors': [message]})
    if hasattr(data, 'copy'):
      data = data.copy()
    else:
      data = dict(data)
    if 'pose_policy' in data:
      raise serializers.ValidationError({
        'pose_policy': ['This field is no longer supported; use pose_locked.']
      })
    return super().to_internal_value(data)

  def validate_name(self, value):
    if self.instance is None and 'sensor_id' not in self.initial_data:
      error = self.camera_id_topic_error(value.replace(" ", "_"))
      if error:
        raise serializers.ValidationError(error)

    if self.instance:
      return value

    qs = Cam.objects.filter(name=value)
    if not qs.exists():
      return value

    cam = qs.first()
    if hasattr(cam, 'scene') and cam.scene is not None:
      raise serializers.ValidationError(f"A camera with the name '{value}' already exists.")
    raise serializers.ValidationError(f"orphaned camera with the name '{value}' already exists.")

  def validate_camerachain(self, value):
    """Reject camerachain values that reference models missing from model-config."""
    modelconfig = None
    if hasattr(self, 'initial_data') and 'modelconfig' in self.initial_data:
      modelconfig = self.initial_data.get('modelconfig')
    elif self.instance is not None:
      modelconfig = self.instance.modelconfig
    try:
      return validate_camerachain(value, modelconfig or 'model_config.json')
    except DjangoValidationError as e:
      raise serializers.ValidationError(
        e.messages if hasattr(e, 'messages') else [str(e)]) from e

  def create_update(self, validated_data, instance=None):
    is_update = instance is not None
    scene_uid = validated_data.pop('scene', None)
    if scene_uid is not None:
      scene_pk = scene_uid["pk"] if isinstance(scene_uid, dict) else scene_uid
      validated_data["scene_id"] = Scene._meta.pk.to_python(scene_pk)

    validated_data['type'] = "camera"

    self.map_intrinsics_fields(validated_data)
    self.map_distortion_fields(validated_data)
    self.map_transform_fields(validated_data)
    self.map_resolution_fields(validated_data)
    # REST / 3D save authors durable calibration unless a caller set origin
    # (e.g. scene import uses manager.import).
    if 'calibration_origin' not in validated_data and (
        'transforms' in validated_data or 'transform_type' in validated_data
        or not is_update):
      validated_data['calibration_origin'] = POSE_ORIGIN_MANAGER_REST

    # Save and pose computation share a transaction so an unusable pose is not persisted.
    with transaction.atomic():
      if not is_update:
        self.default_sensor_id(validated_data)
        instance = super().create(validated_data)
      else:
        self.update_camera(instance, validated_data)

      try:
        self.create_camera_instance(instance)
      except (ValueError, IndexError, cv2.error):
        raise serializers.ValidationError({'transforms': f"Cannot compute camera pose."})
    return instance

  @staticmethod
  def default_sensor_id(validated_data):
    """Derive a missing sensor_id from the camera name, with spaces replaced by underscores."""
    if validated_data.get('sensor_id') is not None:
      return
    name = validated_data.get('name')
    validated_data['sensor_id'] = name.replace(" ", "_") if name is not None else None

  def update_camera(self, instance, validated_data):
    previous_sensor_id = instance.sensor_id
    instance._pose_supplied = 'transforms' in validated_data
    try:
      super().update(instance, validated_data)
    finally:
      instance._pose_supplied = False
    if instance.sensor_id != previous_sensor_id:
      self.rebind_camera_pipeline(instance)

  @staticmethod
  def rebind_camera_pipeline(instance):
    """Restart the camera's DLSPS pipeline so it publishes under the new camera ID."""
    if not settings.ENABLE_MLOPS_FLOW:
      return
    sensor_id = instance.sensor_id

    def report_warnings(warnings):
      for warning in warnings:
        log.warning(f"REST update of camera {sensor_id}: {warning}")

    reconcile_camera_pipeline(instance.pk, on_warnings=report_warnings)

  def create(self, validated_data):
    return self.create_update(validated_data)

  def update(self, instance, validated_data):
    if not settings.ENABLE_MLOPS_FLOW:
      return self.create_update(validated_data, instance)
    with transaction.atomic():
      self.refresh_locked(instance)
      return self.create_update(validated_data, instance)

  @staticmethod
  def refresh_locked(instance):
    """Lock the camera row and reload it before applying the update.

    The view loads the camera before validation, so without this a concurrent change (for example
    a pipeline selected in the UI) would be overwritten with the stale values of the fields this
    request does not set, and the DLSPS pipeline would no longer match the camera.
    """
    if Cam.objects.select_for_update().filter(pk=instance.pk).first() is None:
      raise NotFound(f"Camera {instance.sensor_id} no longer exists.")
    instance.refresh_from_db()
    instance._original_sensor_id = instance.sensor_id
    instance._original_name = instance.name

  def map_resolution_fields(self, validated_data):
    resolution = self.initial_data.get('resolution', None)
    if not resolution:
      if self.instance is None:
        self.infer_initial_resolution(validated_data)
      return
    # Exports emit [width, height]; the UI form posts {"width": .., "height": ..}.
    if isinstance(resolution, (list, tuple)):
      if len(resolution) != 2:
        raise serializers.ValidationError({"resolution": "must be [width, height]"})
      width, height = resolution
    elif isinstance(resolution, dict):
      width, height = resolution.get('width'), resolution.get('height')
    else:
      raise serializers.ValidationError(
        {"resolution": "must be [width, height] or {width, height}"})
    if width is None or height is None:
      raise serializers.ValidationError({"resolution": "must provide both width and height"})
    if not all(_is_number(value) and 0 < float(value) <= MAX_RESOLUTION
               for value in (width, height)):
      raise serializers.ValidationError(
        {"resolution": f"width and height must be numbers between 1 and {MAX_RESOLUTION}"})
    validated_data.update({'width': int(float(width)), 'height': int(float(height))})
    return

  def infer_initial_resolution(self, validated_data):
    """Estimate a centered sensor frame only when registration omits its dimensions."""
    center = [validated_data.get('intrinsics_cx'), validated_data.get('intrinsics_cy')]
    if not all(isinstance(v, (int, float)) and math.isfinite(v) and v >= 0.5
               for v in center):
      return
    width, height = (round(v * 2) for v in center)
    validated_data.update({'width': width, 'height': height})
    log.warning("Camera registration omitted resolution; estimating %sx%s from intrinsics",
                width, height)

  def map_intrinsics_fields(self, validated_data):
    intrinsics = self.initial_data.get('intrinsics', None)
    if not intrinsics:
      return

    invalid = serializers.ValidationError({"intrinsics": "invalid intrinsics: \""
                                           + str(intrinsics) + "\""})
    if not isinstance(intrinsics, dict):
      raise invalid
    try:
      array = CameraIntrinsics.intrinsicsDictToList(intrinsics)
    except ValueError:
      raise invalid
    if not all(_is_number(val) for val in array):
      raise invalid

    extended_data = {'intrinsics_' + key: None for key in CameraIntrinsics.INTRINSICS_KEYS}
    for key, val in zip(CameraIntrinsics.INTRINSICS_KEYS, array):
      extended_data['intrinsics_' + key] = float(val)
    validated_data.update(extended_data)

    return

  def map_distortion_fields(self, validated_data):
    distortion = self.initial_data.get('distortion', None)
    if not distortion:
      return

    invalid = serializers.ValidationError({"distortion": "invalid distortion: \""
                                           + str(distortion) + "\""})
    if not isinstance(distortion, dict):
      raise invalid
    array = CameraIntrinsics.distortionDictToList(distortion)
    if not all(_is_number(val) for val in array):
      raise invalid

    # Cam only stores k1,k2,p1,p2,k3; CameraIntrinsics.DISTORTION_KEYS has more
    # (k4-k6, s1-s4, taux, tauy) that aren't model fields and would crash create().
    model_keys = CameraIntrinsics.DISTORTION_KEYS[:5]
    extended_data = {'distortion_' + key: None for key in model_keys}
    for key, val in zip(model_keys, array):
      extended_data['distortion_' + key] = float(val)
    validated_data.update(extended_data)

    return

  def map_transform_fields(self, validated_data):
    transform_type = self.initial_data.get("transform_type", None)
    extended_data = {}

    if transform_type in (EULER, QUATERNION) \
       and all(key in self.initial_data for key in ('translation', 'rotation', 'scale')):
      translation = _number_list(self.initial_data['translation'], 'translation', (3,))
      rotation = _number_list(self.initial_data['rotation'], 'rotation',
                              (4,) if transform_type == QUATERNION else (3,))
      scale = _number_list(self.initial_data['scale'], 'scale', (3,))
      rotation, transform_type = _normalized_rotation(transform_type, rotation)
      extended_data['transforms'] = translation + rotation + scale

    elif transform_type == POINT_CORRESPONDENCE:
      transforms = self.initial_data.get('transforms', None)
      if transforms is not None:
        transforms = _number_list(transforms, 'transforms')
      extended_data['transforms'] = transforms

    if extended_data:
      extended_data.update({
        'type': "camera",
        'transform_type': transform_type,
      })
      validated_data.update(extended_data)
    return

  def create_camera_instance(self, instance):
    if instance.scene is None:
      return

    if instance.cam.transforms is None:
      return

    if instance.sensor_id in instance.scene.scenescapeScene.cameras:
      instance.scene.scenescapeScene.cameras.pop(instance.sensor_id)

    instance.scene.scenescapeSceneUpdateSensors(instance.scene.scenescapeScene)
    return

  def get_intrinsics(self, obj):
    cam = obj.cam
    if cam.intrinsics_fx != None and cam.intrinsics_fy != None \
       and cam.intrinsics_cx != None and cam.intrinsics_cy != None:
      return {
        'fx': cam.intrinsics_fx,
        'fy': cam.intrinsics_fy,
        'cx': cam.intrinsics_cx,
        'cy': cam.intrinsics_cy,
      }
    elif cam.intrinsics_fx != None and cam.intrinsics_fy != None:
      return {
        'hfov': cam.intrinsics_fx,
        'vfov': cam.intrinsics_fy,
      }
    elif cam.intrinsics_fx != None:
      return {
        'fov': cam.intrinsics_fx,
      }
    return None

  def get_distortion(self, obj):
    cam = obj.cam
    distortion = {}
    for key in CameraIntrinsics.DISTORTION_KEYS:
      ext_key = 'distortion_' + key
      val = getattr(cam, ext_key, None)
      if val is None:
        break
      distortion[key] = val
    if not distortion:
      distortion = None
    return distortion

  def get_resolution(self, obj):
    cam = obj.cam
    if cam.width is None or cam.height is None:
      return None
    return [cam.width, cam.height]

  def get_pose_provenance(self, obj):
    origin = getattr(obj.cam, 'calibration_origin', None) or POSE_ORIGIN_MANAGER_REST
    return {'class': POSE_CLASS_CALIBRATION, 'origin': origin}

  def get_translation(self, obj):
    if not obj.scene:
      return None

    self.create_camera_instance(obj)

    camera = obj.scene.scenescapeScene.cameraWithID(obj.sensor_id)
    return camera.pose.translation.asNumpyCartesian.tolist() if camera \
      and hasattr(camera, 'pose') else None

  def get_rotation(self, obj):
    if not obj.scene:
      return None

    self.create_camera_instance(obj)

    camera = obj.scene.scenescapeScene.cameraWithID(obj.sensor_id)
    rotation = getattr(camera.pose, 'euler_rotation', None) \
      if camera and hasattr(camera, 'pose') else None
    if rotation is None:
      return None
    # Pose stores a NumPy vector; archives and REST must round-trip a JSON list.
    return rotation.tolist() if hasattr(rotation, 'tolist') else list(rotation)

  def get_pose_matrix(self, obj):
    if not obj.scene:
      return None

    self.create_camera_instance(obj)

    camera = obj.scene.scenescapeScene.cameraWithID(obj.sensor_id)
    pose_mat = getattr(camera.pose, 'pose_mat', None) \
      if camera and hasattr(camera, 'pose') else None
    return pose_mat.tolist() if pose_mat is not None else None

  def get_transform(self, obj):
    if not obj.scene:
      return None
    return obj.cam.transforms

  def get_transform_type(self, obj):
    if not obj.scene:
      return None
    return obj.cam.transform_type

  def get_scale(self, obj):
    if not obj.scene:
      return None
    camera = obj.scene.scenescapeScene.cameraWithID(obj.sensor_id)
    return camera.pose.scale if camera and hasattr(camera, 'pose') else None

  def validate(self, data):
    fields = set(self.initial_data)
    is_metadata_only = self.partial and (
      fields <= {'scene', 'pose_locked'} or fields <= {'intrinsics', 'distortion', 'resolution'})
    if not is_metadata_only and 'name' not in data:
      raise serializers.ValidationError({'name': ['This field is required.']})
    _validate_scene_exists(data)
    if data.get('use_camera_pipeline'):
      pipeline = data.get('camera_pipeline')
      if pipeline in (None, '') and self.instance is not None:
        pipeline = getattr(self.instance, 'camera_pipeline', None)
      if not pipeline:
        raise serializers.ValidationError({
          'camera_pipeline': 'camera_pipeline cannot be empty when use_camera_pipeline is true.'
        })
    return data

  class Meta:
    model = Cam
    fields = ['id'] + CAM_SERIALIZER_FIELDS

class RegionSerializer(NonNullSerializer):
  name = serializers.CharField(max_length=200)
  uid = serializers.SerializerMethodField('get_uuid')
  points = PointsSerializerField()
  scene = serializers.CharField(source='scene.pk')
  color_ranges = RegionOccupancyThresholdSerializer(source='roi_occupancy_threshold', required=False)
  roi_type = serializers.CharField(max_length=150, required=False, allow_blank=True)

  def validate(self, data):
    _validate_scene_exists(data)
    return data

  def create_update(self, validated_data, instance=None):
    is_update = instance is not None
    visibility_only = is_update and set(validated_data) == {'visible'}

    scene_uid = validated_data.pop('scene', None)
    if scene_uid is not None:
      validated_data['scene_id'] = scene_uid['pk']
    points = validated_data.pop('points', None)
    color_ranges = validated_data.pop('roi_occupancy_threshold', None)

    if color_ranges:
      RegionOccupancyThresholdSerializer.validateColorRanges(color_ranges)

    if not is_update:
      instance = super().create(validated_data)
    else:
      super().update(instance, validated_data)

    if points:
      PointsSerializerField.link_points(instance, points)

    if color_ranges:
      RegionOccupancyThresholdSerializer.linkRegionOccupancyThreshold(instance, color_ranges)

    if not visibility_only:
      instance.notifydbupdate()
    return instance

  def create(self, validated_data):
    return self.create_update(validated_data)

  def update(self, instance, validated_data):
    return self.create_update(validated_data, instance)

  def get_uuid(self, obj):
    return str(obj.uuid)

  class Meta:
    model = Region
    fields = ['uid', 'name', 'points', 'scene', 'buffer_size', 'height', 'volumetric', 'color_ranges',
              'visible', 'roi_type']

class TripwireSerializer(RegionSerializer):
  tripwire_type = serializers.CharField(max_length=150, required=False, allow_blank=True)

  class Meta:
    model = Tripwire
    fields = ['uid', 'name', 'points', 'height', 'scene', 'visible', 'tripwire_type']

class MapCornersLLAField(serializers.JSONField):
  """Accept a parsed list or a JSON string (multipart form posts)."""

  def to_internal_value(self, data):
    if isinstance(data, str):
      raw = data.strip()
      if not raw:
        return None
      try:
        data = json.loads(raw)
      except json.JSONDecodeError:
        self.fail('invalid')
    return super().to_internal_value(data)


class FloatListField(serializers.ListField):
  """List of floats that also accepts a JSON string from multipart forms."""

  def __init__(self, **kwargs):
    kwargs.setdefault("child", serializers.FloatField())
    super().__init__(**kwargs)

  def to_internal_value(self, data):
    # Multipart may deliver the JSON payload as a bare string or as a
    # single-element list containing that string.
    if isinstance(data, (list, tuple)) and len(data) == 1 and isinstance(
      data[0], str
    ):
      data = data[0]
    if isinstance(data, str):
      raw = data.strip()
      if not raw:
        return []
      try:
        data = json.loads(raw)
      except json.JSONDecodeError:
        self.fail("not_a_list", input_type=type(data).__name__)
    if not isinstance(data, (list, tuple)):
      self.fail("not_a_list", input_type=type(data).__name__)
    return super().to_internal_value(data)


class TransformSerializerField(serializers.DictField):
  def to_representation(self, obj):
    return obj.asDict

  def to_internal_value(self, data):
    return data

class SceneSerializer(NonNullSerializer):
  name = serializers.CharField(max_length=150)
  uid = serializers.SerializerMethodField('get_uid')
  cameras = serializers.SerializerMethodField('get_cameras')
  sensors = serializers.SerializerMethodField('get_sensors')
  regions = RegionSerializer(many=True, read_only=True)
  tripwires = TripwireSerializer(many=True, read_only=True)
  parent = serializers.CharField(source='parent.parent.pk', required=False, allow_null=True)
  transform = TransformSerializerField(source='parent.cameraPose', required=False, allow_null=True)
  mesh_translation = serializers.SerializerMethodField('get_translation')
  mesh_rotation = serializers.SerializerMethodField('get_rotation')
  mesh_scale = serializers.SerializerMethodField('get_scale')
  children = serializers.SerializerMethodField('get_children')
  map_processed = serializers.DateTimeField(format=f"{DATETIME_FORMAT}Z", required=False, allow_null=True)
  trs_matrix = serializers.SerializerMethodField('get_trs_matrix')
  georeferenced = serializers.SerializerMethodField('get_georeferenced')
  map_corners_lla = MapCornersLLAField(required=False, allow_null=True)
  # Model BooleanFields use Yes/No choices; without an explicit BooleanField
  # DRF treats them as ChoiceField and rejects multipart "true"/"false".
  output_lla = serializers.BooleanField(required=False, allow_null=True)
  use_tracker = serializers.BooleanField(required=False, default=True)
  map_contributor = serializers.CharField(required=False, allow_blank=True, max_length=200)
  source = serializers.CharField(required=False, allow_blank=True, write_only=True, max_length=32)
  map_source = serializers.SerializerMethodField('get_map_source')
  mapping_artifacts = serializers.SerializerMethodField('get_mapping_artifacts')
  calibration_markers = serializers.SerializerMethodField('get_calibration_markers')

  def get_calibration_markers(self, obj):
    return CalibrationMarkerSerializer(
      CalibrationMarker.objects.filter(scene=obj), many=True).data

  def validate(self, attrs):
    if not self.initial_data:
      raise serializers.ValidationError({'body': ['Request body is required.']})

    self._validate_request_name(attrs)

    allowed = set(self.fields.keys()) | {
        "mesh_translation",
        "mesh_rotation",
        "mesh_scale",
        "transform_source",
    }

    incoming = set(self.initial_data.keys())
    unknown = incoming - allowed
    if unknown:
      raise serializers.ValidationError({field: ["Unknown field."] for field in unknown})

    read_only_fields = {'uid', 'map_source', 'mapping_artifacts'}
    attempted = set(self.initial_data.keys()) & read_only_fields

    if attempted:
      raise serializers.ValidationError({field: ["This field is read-only."] for field in attempted})

    self._validate_trs_matrix()
    self._validate_output_lla(attrs)

    return super().validate(attrs)

  def _validate_request_name(self, attrs):
    name = attrs.get('name', None)
    if (name is None and not self.partial) or (name is not None and not name.strip()):
      raise serializers.ValidationError({'name': ['This field is required.']})

  def _validate_trs_matrix(self):
    trs_matrix = self.initial_data.get('trs_matrix', None)
    if trs_matrix is not None and (
        not isinstance(trs_matrix, list) or len(trs_matrix) != 4
        or not all(isinstance(row, list) and len(row) == 4 and all(_is_number(v) for v in row)
                   for row in trs_matrix)):
      raise serializers.ValidationError({'trs_matrix': ['Must be a 4x4 matrix of numbers.']})

  def _validate_output_lla(self, attrs):
    if attrs.get('output_lla') is True:
      incoming_map_corners = attrs.get('map_corners_lla', None)
      existing_map_corners = getattr(self.instance, 'map_corners_lla', None)

      if incoming_map_corners is None and existing_map_corners is None:
        raise serializers.ValidationError({
          'map_corners_lla': ['This field must be set when enabling output_lla.']
        })

  def validate_name(self, value):
    try:
      validate_scene_name(value)
    except DjangoValidationError as e:
      raise serializers.ValidationError(e.message)

    qs = Scene.objects.filter(name=value)

    if self.instance:
      qs = qs.exclude(pk=self.instance.pk)

    if qs.exists():
      raise serializers.ValidationError(f"A scene with the name '{value}' already exists.")
    return value

  def validate_parent(self, value):
    if value is None:
      return value
    try:
      parent_pk = Scene._meta.pk.to_python(value)
    except DjangoValidationError:
      raise serializers.ValidationError("Must be a valid scene UUID.")
    if not Scene.objects.filter(pk=parent_pk).exists():
      raise serializers.ValidationError("Scene with given UUID does not exist.")
    return value

  def get_trs_matrix(self, obj):
    if obj.trs_matrix:
      return obj.trs_matrix
    return None

  def get_georeferenced(self, obj):
    from scene_common.geospatial_hierarchy import scene_is_georeferenced
    return scene_is_georeferenced(obj.output_lla, obj.map_corners_lla)

  def get_map_source(self, obj):
    source_map = obj.default_source_map
    return source_map.method if source_map else None

  def get_mapping_artifacts(self, obj):
    from manager.mapping_store import isoformat_z
    rows = obj.mapping_artifacts.order_by("method")
    artifacts = []
    for row in rows:
      artifacts.append({
        "id": str(row.id),
        "method": row.method,
        "created": isoformat_z(row.created),
        "contributor": row.contributor,
        "sha256": row.sha256,
        "fiducials": row.fiducials or [],
        "manifest": row.manifest or {},
      })
    return artifacts

  def to_representation(self, instance):
    ret = super().to_representation(instance)
    if ret.get('trs_matrix') is None or ret.get('output_lla') is False:
      ret.pop('trs_matrix', None)
    return ret

  def get_uid(self, obj):
    return obj.id

  def get_cameras(self, obj):
    queryset = Cam.objects.filter(scene=obj)
    return CamSerializer(queryset, many=True, context=self.context).data

  def get_sensors(self, obj):
    queryset = [SingletonSensor.objects.get(pk=x.id) for x in obj.sensor_set.all()
                if x.type == "generic"]
    return SingletonSerializer(queryset, many=True).data

  def get_rotation(self, obj):
    # Do not treat 0.0 as "missing" — a 0° X with non-zero Y/Z is valid.
    return [
      obj.rotation_x if obj.rotation_x is not None else 0.0,
      obj.rotation_y if obj.rotation_y is not None else 0.0,
      obj.rotation_z if obj.rotation_z is not None else 0.0,
    ]

  def get_translation(self, obj):
    return [
      obj.translation_x if obj.translation_x is not None else 0.0,
      obj.translation_y if obj.translation_y is not None else 0.0,
      obj.translation_z if obj.translation_z is not None else 0.0,
    ]

  def get_scale(self, obj):
    return [
      obj.scale_x if obj.scale_x is not None else 1.0,
      obj.scale_y if obj.scale_y is not None else 1.0,
      obj.scale_z if obj.scale_z is not None else 1.0,
    ]

  def get_children(self, obj):
    children = []

    # Separate child scenes with actual linked scenes
    need_to_serialize = []
    child_links = []

    for link in obj.children.all():
      if link.child is None:
        children.append({'name': link.child_name})
      else:
        need_to_serialize.append(link.child)
        child_links.append(link)

    # Serialize scenes and their links
    serialized_scenes = SceneSerializer(
        need_to_serialize, many=True, context=self.context).data
    serialized_links = ChildSceneSerializer(
        child_links, many=True, context=self.context).data

    # Build a mapping from child UID to its link dict
    link_map = {
        str(link['child']): link
        for link in serialized_links
    }

    for scene in serialized_scenes:
      uid = str(scene['uid'])
      if uid in link_map:
        scene['link'] = link_map[uid]

    return children + serialized_scenes

  @staticmethod
  def check_circular_dependency(parent_scene, child_scene):
    # Check if any of the descendants of the child scene are the parent before linking
    child_scene_children = ChildScene.objects.filter(parent=child_scene)
    for child in child_scene_children:
      stack = [child]
      while stack:
        current_child = stack.pop()
        if parent_scene == current_child.child:
          raise serializers.ValidationError(f"Cannot link \"{parent_scene}\" with "
                                            f"\"{child_scene}\" due to circular dependency")
        for child_node in ChildScene.objects.filter(parent=current_child.child):
          stack.append(child_node)
    return

  def link_parent(self, parent_uid, child_scene):
    parent_scene = Scene.objects.get(pk=parent_uid)
    self.check_circular_dependency(parent_scene, child_scene)
    child_link = ChildScene.objects.create(parent=parent_scene, child=child_scene)
    return child_link

  def update_child_transform(self, child_scene, pose_dict):
    if not pose_dict:
      return
    pose = CameraPose(pose_dict, None)
    ChildScene.objects.filter(pk=child_scene.pk).update(
        transform_type=EULER,
        transform1=pose.translation.x,
        transform2=pose.translation.y,
        transform3=pose.translation.z,
        transform4=pose.euler_rotation[0],
        transform5=pose.euler_rotation[1],
        transform6=pose.euler_rotation[2],
        transform7=pose.scale[0],
        transform8=pose.scale[1],
        transform9=pose.scale[2]
    )
    return

  @staticmethod
  def _validate_map_source(map_source):
    if not map_source:
      return
    from django.core.exceptions import ValidationError as DjangoValidationError
    from manager.mapping_store import validate_slug
    try:
      validate_slug(str(map_source))
    except DjangoValidationError as exc:
      raise serializers.ValidationError({"source": exc.messages})

  @staticmethod
  def _parent_link_request(child_data):
    """(parent pk, camera pose) requested through the nested ``parent`` payload."""
    child_data = child_data or {}
    parent_uid = child_data['parent']['pk'] if 'parent' in child_data else None
    return parent_uid, child_data.get('cameraPose')

  def _apply_map_upload(self, instance, validated_data, map_path, request_keys):
    """Store an uploaded map; True when a GLB was placed explicitly."""
    if not map_path:
      return False
    if instance.use_glb_map:
      raise serializers.ValidationError({
        'map': ['A GLB map is applied to this scene. Remove it before uploading a new map.']
      })
    validated_data.pop('map', None)
    ext = self._save_map_upload(instance, map_path)
    explicit_mesh_transform = any(
      key in request_keys for key in ('mesh_rotation', 'mesh_translation', 'mesh_scale'))
    if ext == ".glb":
      self._prepare_glb_upload(instance, validated_data, explicit_mesh_transform)
      return True
    instance._explicit_mesh_transform = explicit_mesh_transform
    return False

  def _apply_child_pose(self, instance, transform):
    child_link = getattr(instance, 'parent', None)
    if not child_link:
      return
    transform_source = self.initial_data.get(
        'transform_source', TRANSFORM_SOURCE_MANUAL)
    should_compute = (
        transform_source == TRANSFORM_SOURCE_GEOSPATIAL
        or (not transform and scenes_are_georeferenced(child_link.parent, instance))
    )
    if should_compute:
      apply_geospatial_pose(child_link)
    elif transform:
      self.update_child_transform(child_link, transform)

  @staticmethod
  def _persist_scene(instance, validated_data, is_update, map_path, send_update_command):
    if is_update:
      for key, value in validated_data.items():
        setattr(instance, key, value)
      instance.save(send_update_command=send_update_command)
      return
    if map_path:
      instance.save(send_update_command=False)
    instance.notifyDbUpdate()

  @staticmethod
  def _sync_runtime_scene(instance, validated_data):
    # Apply only fields present in this request so False/None updates reach the
    # cached SceneLoader and omitted fields do not reset runtime defaults.
    updates = {
      key: validated_data[key]
      for key in ('output_lla', 'map_corners_lla', 'use_tracker')
      if key in validated_data
    }
    if not updates:
      return
    runtime = instance.scenescapeScene
    for key, value in updates.items():
      setattr(runtime, key, value)

  def create_update(self, validated_data, instance=None):
    is_update = instance is not None
    map_source = validated_data.pop('source', None)
    self._validate_map_source(map_source)

    map_path = validated_data.get('map', None)
    trs_matrix =  self.initial_data.get('trs_matrix', None)
    request_keys = set(self.initial_data.keys())
    send_update_command = not (is_update and request_keys == {"trs_matrix"})

    self.handleMeshTransform(self.initial_data, validated_data)
    parent_uid, transform = self._parent_link_request(validated_data.pop('parent', None))

    if not is_update:
      instance = Scene(**{key: value for key, value in validated_data.items() if key != 'map'})
      with transaction.atomic():
        Scene.objects.bulk_create([instance])
        instance.refresh_from_db()

    if trs_matrix is not None:
      Scene.objects.filter(pk=instance.pk).update(trs_matrix=trs_matrix)
      instance.trs_matrix = trs_matrix

    glb_map_handled = self._apply_map_upload(instance, validated_data, map_path, request_keys)

    if parent_uid:
      self.link_parent(parent_uid, instance)
    self._apply_child_pose(instance, transform)

    # Avoid model.save() re-running autoAlign after explicit GLB placement.
    if glb_map_handled:
      instance._original_map = instance.map.name
    self._persist_scene(instance, validated_data, is_update, map_path, send_update_command)
    self._sync_runtime_scene(instance, validated_data)
    self._record_source_map(instance, map_path, map_source)
    return instance

  @staticmethod
  def _save_map_upload(instance, upload):
    upload.seek(0)
    filename = os.path.basename(upload.name)
    ext = os.path.splitext(filename)[1].lower()
    if ext == ".ply":
      from scene_common.mesh_util import extractMeshFromPointCloud
      with tempfile.TemporaryDirectory() as temp_dir:
        ply_path = os.path.join(temp_dir, filename)
        with open(ply_path, 'wb') as handle:
          for chunk in upload.chunks():
            handle.write(chunk)
        glb_file = extractMeshFromPointCloud(ply_path)
        if not glb_file or not os.path.exists(glb_file):
          raise serializers.ValidationError("Error processing .ply file")
        with open(glb_file, 'rb') as handle:
          instance.map.save(os.path.basename(glb_file), File(handle), save=False)
      return ".glb"
    instance.map.save(filename, upload, save=False)
    return ext

  @staticmethod
  def _prepare_glb_upload(instance, validated_data, explicit_mesh_transform):
    if explicit_mesh_transform:
      for key in (
          'rotation_x', 'rotation_y', 'rotation_z',
          'translation_x', 'translation_y', 'translation_z',
          'scale_x', 'scale_y', 'scale_z',
      ):
        if key in validated_data:
          setattr(instance, key, validated_data[key])
    else:
      instance.autoAlignSceneMap()
    instance.map_processed = None
    instance.saveThumbnail()
    Scene.objects.filter(pk=instance.pk).update(
      thumbnail=instance.thumbnail, scale=instance.scale,
      map_origin_x=instance.map_origin_x, map_origin_y=instance.map_origin_y,
      rotation_x=instance.rotation_x, rotation_y=instance.rotation_y, rotation_z=instance.rotation_z,
      translation_x=instance.translation_x, translation_y=instance.translation_y,
      translation_z=instance.translation_z,
    )

  def _record_source_map(self, instance, map_path, map_source):
    from manager.mapping_store import (
      MappingStoreError, clear_default_source_map, record_glb_source_map, update_active_source_map,
    )
    if not map_path:
      if instance.map:
        update_active_source_map(instance)
      return
    if not instance.map:
      return
    Scene.objects.filter(pk=instance.pk).update(map=instance.map.name)
    try:
      ext = os.path.splitext(instance.map.name)[1].lower()
      if ext == ".glb":
        record_glb_source_map(instance, map_source, instance.map_contributor)
      else:
        clear_default_source_map(instance)
    except MappingStoreError as exc:
      logger.exception("Failed to record source map for scene id=%s", instance.pk, exc_info=exc)
      raise serializers.ValidationError({
        "source": ["Unable to process source map metadata."]
      })

  def create(self, validated_data):
    return self.create_update(validated_data)

  def update(self, instance, validated_data):
    return self.create_update(validated_data, instance)

  def handleMeshTransform(self, data, validated_data):
    for trans_type in ('translation', 'rotation', 'scale'):
      key = f'mesh_{trans_type}'
      if key not in data:
        continue
      values = self._meshTransformValues(data[key], key)
      for axis, value in zip(('x', 'y', 'z'), values):
        self._validateMeshTransformAxis(trans_type, key, axis, value)
        validated_data[f'{trans_type}_{axis}'] = float(value)
    return

  @staticmethod
  def _validateMeshTransformAxis(trans_type, key, axis, value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
      raise serializers.ValidationError({
        key: f'Axis "{axis}" must be a finite number.'
      })
    if trans_type == 'scale' and value == 0:
      raise serializers.ValidationError({
        key: f'Axis "{axis}" must be non-zero.'
      })

  @staticmethod
  def _meshTransformValues(value, key):
    # Accept legacy wrapped form strings as well as JSON vectors.
    if isinstance(value, (list, tuple)) and len(value) == 1 and isinstance(value[0], str):
      value = value[0]
    if isinstance(value, str):
      try:
        value = json.loads(value)
      except json.JSONDecodeError as exc:
        raise serializers.ValidationError({
          key: 'Must be a list of exactly 3 numeric values [x, y, z].'
        }) from exc
    if not isinstance(value, (list, tuple)) or len(value) != 3:
      raise serializers.ValidationError({
        key: 'Must be a list of exactly 3 numeric values [x, y, z].'
      })
    return value

  class Meta:
    model = Scene
    fields = ['uid', 'name', 'map_type', 'use_tracker', 'output_lla', 'trs_matrix', 'map_corners_lla', 'map', 'thumbnail', 'cameras', 'sensors', 'regions',
              'tripwires', 'parent', 'transform', 'mesh_translation', 'mesh_rotation',
              'mesh_scale', 'scale', 'children', 'regulated_rate', 'external_update_rate',
              'camera_calibration', 'apriltag_size', 'map_processed', 'polycam_data',
              'number_of_localizations', 'global_feature', 'local_feature', 'matcher',
              'minimum_number_of_matches', 'inlier_threshold', 'geospatial_provider', 'map_zoom',
              'map_center_lat', 'map_center_lng', 'map_bearing', 'georeferenced', 'map_contributor',
              'source', 'map_source', 'mapping_artifacts', 'calibration_markers',
              'base_map', 'base_scale', 'use_glb_map']
    read_only_fields = ['base_map', 'base_scale', 'use_glb_map']

class PubSubACLSerializer(NonNullSerializer):
  class Meta:
    model = PubSubACL
    fields = ['topic', 'access']

class UserSerializer(NonNullSerializer):
  uid = serializers.CharField(source="pk", read_only=True)
  acls = PubSubACLSerializer(many=True, required=False)

  def validate(self, attrs):
    is_update = self.instance is not None

    if not is_update:
      username = attrs.get('username', None)
      password = attrs.get('password', None)

      if not username or not username.strip():
        raise serializers.ValidationError({'username': ['This field is required.']})
      if not password:
        raise serializers.ValidationError({'password': ['This field is required.']})

    else:
      if 'username' in self.initial_data:
        username = attrs.get('username', '')
        if not username or not username.strip():
          raise serializers.ValidationError({'username': ['This field may not be blank.']})

      if 'password' in self.initial_data:
        password = attrs.get('password', '')
        if not password or not password.strip():
          raise serializers.ValidationError({'password': ['This field may not be blank.']})

    return super().validate(attrs)

  def create_update(self, validated_data, instance=None):
    is_update = instance is not None

    password = validated_data.pop('password', None)
    acl_data = validated_data.pop('acls', [])
    if password is not None:
      validated_data['password'] = make_password(password)

    if not is_update:
      instance = super().create(validated_data)
    else:
      super().update(instance, validated_data)

    if acl_data:
      if is_update:
        instance.acls.all().delete()
      for acl in acl_data:
        PubSubACL.objects.create(user=instance, **acl)
    return instance

  def create(self, validated_data):
    return self.create_update(validated_data)

  def update(self, instance, validated_data):
    return self.create_update(validated_data, instance)

  class Meta:
    model = User
    fields = ['uid', 'username', 'password', 'is_active', 'is_staff', 'is_superuser', 'first_name', 'last_name',
              'email', 'acls']

    extra_kwargs = {
      'password': {'write_only': True},
      'is_staff': {'read_only': True},
      'is_superuser': {'read_only': True}
    }

class Asset3DSerializer(NonNullSerializer):
  uid = serializers.CharField(source='pk', read_only=True)
  name = serializers.CharField(max_length=150)
  # Model BooleanFields use Yes/No choices; without an explicit BooleanField
  # DRF treats them as ChoiceField and rejects multipart "true"/"false".
  project_to_map = serializers.BooleanField(required=False, allow_null=True)
  rotation_from_velocity = serializers.BooleanField(required=False, allow_null=True)
  is_static = serializers.BooleanField(required=False, allow_null=True)
  # Multipart FormData sends JSON strings for these list fields.
  geometric_center = FloatListField(required=False, allow_null=True)
  center_of_mass = FloatListField(required=False, allow_null=True)
  friction_coefficients = FloatListField(required=False, allow_null=True)

  def validate_name(self, value):
    qs = Asset3D.objects.filter(name=value)
    if self.instance is not None:
      qs = qs.exclude(pk=self.instance.pk)
    if qs.exists():
      raise serializers.ValidationError(f"An object library with the name '{value}' already exists.")
    return value

  def _wants_clear_model(self):
    raw = self.initial_data
    if raw is None:
      return False
    flag = raw.get("clear_model_3d")
    if isinstance(flag, (list, tuple)):
      flag = flag[0] if flag else ""
    return str(flag).strip().lower() in ("1", "true", "yes")

  # On SQLite these ListFields map to unvalidated JSON fields, so check them here.
  def _validate_number_list(self, value):
    if value is None:
      return value
    if not isinstance(value, (list, tuple)) or not all(_is_number(item) for item in value):
      raise serializers.ValidationError("Must be a list of numbers.")
    return [float(item) for item in value]

  validate_geometric_center = _validate_number_list
  validate_center_of_mass = _validate_number_list
  validate_friction_coefficients = _validate_number_list

  def create_update(self, validated_data, instance=None):
    clear_model = self._wants_clear_model()
    if clear_model:
      # Prefer explicit clear over a concurrent empty upload field.
      validated_data.pop("model_3d", None)
    is_update = instance is not None
    if not is_update:
      instance = super().create(validated_data)
    else:
      super().update(instance, validated_data)
    if clear_model and instance is not None:
      if instance.model_3d:
        instance.model_3d.delete(save=False)
      instance.model_3d = None
      instance.save(update_fields=["model_3d"])
    return instance

  def create(self, validated_data):
    return self.create_update(validated_data)

  def update(self, instance, validated_data):
    return self.create_update(validated_data, instance)

  class Meta:
    model = Asset3D
    fields = ['uid', 'name', 'x_size', 'y_size', 'z_size', 'tracking_radius', 'shift_type', 'mark_color',
              'mark_geometry', 'model_3d', 'scale', 'scale_x', 'scale_y', 'scale_z',
              'project_to_map', 'rotation_from_velocity',
              'rotation_x', 'rotation_y', 'rotation_z', 'translation_x', 'translation_y', 'translation_z',
              'x_buffer_size', 'y_buffer_size', 'z_buffer_size',
              'geometric_center', 'mass', 'center_of_mass', 'is_static', 'ttl',
              'linear_damping', 'angular_damping', 'coefficient_of_restitution', 'friction_coefficients']

class ChildSceneSerializer(NonNullSerializer):
  name = serializers.SerializerMethodField('getChildName')
  uid = serializers.CharField(source='pk', read_only=True)
  transform = TransformSerializerField(source="cameraPose", required=False, allow_null=True)
  # Never echo remote MQTT secrets back to API clients.
  mqtt_password = serializers.CharField(
    write_only=True, required=False, allow_null=True, allow_blank=True)
  child_size_m = serializers.SerializerMethodField()

  def getChildName(self, obj):
    return obj.child.name if obj.child else obj.child_name

  def get_child_size_m(self, obj):
    """Child map extent [width, height] in child-local meters, or None if unknown."""
    if obj.child is None:
      return None
    try:
      corners = scene_local_xyz_corners(obj.child)
    except GeospatialHierarchyError:
      return None
    xs = corners[:, 0]
    ys = corners[:, 1]
    return [float(xs.max() - xs.min()), float(ys.max() - ys.min())]

  def _should_compute_geospatial(self, parent, child, transform_source):
    if transform_source == TRANSFORM_SOURCE_GEOSPATIAL:
      return True
    if transform_source == TRANSFORM_SOURCE_VISUAL:
      return False
    if self.instance is not None:
      return False
    if request_has_explicit_transform(self.initial_data):
      return False
    return scenes_are_georeferenced(parent, child)

  def _apply_geospatial_to_validated(self, validated_data, parent, child):
    pose = compute_pose_for_scenes(parent, child)
    validated_data.update(pose_to_child_fields(pose))
    return pose

  @staticmethod
  def _validate_cache(value):
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
      raise serializers.ValidationError("Must be a list of objects.")
    return value

  validate_cached_rois = _validate_cache
  validate_cached_tripwires = _validate_cache
  validate_cached_sensors = _validate_cache

  REQUIRED_FIELDS = {
    'remote': ['remote_child_id', 'child_name', 'host_name', 'mqtt_username', 'mqtt_password'],
    'local': ['child'],
  }

  def _reject_self_or_duplicate(self, field, value, parent):
    if value == parent:
      raise serializers.ValidationError({field: f'{field} cannot be the same as parent.'})
    existing = ChildScene.objects.filter(**{field: value, 'parent': parent})
    if self.instance:
      existing = existing.exclude(pk=self.instance.pk)
    if existing.exists():
      raise serializers.ValidationError({field: f"{value} already exists for this parent."})

  def _resolved_transform_source(self, data):
    transform_source = data.get('transform_source')
    if transform_source is None and self.instance is not None:
      transform_source = self.instance.transform_source or TRANSFORM_SOURCE_MANUAL
    return TRANSFORM_SOURCE_MANUAL if transform_source is None else transform_source

  def _apply_geospatial_if_needed(self, data, parent, child):
    instance = self.instance
    resolved_parent = parent or (instance.parent if instance else None)
    resolved_child = child
    if resolved_child is None and instance is not None:
      resolved_child = instance.child
    transform_source = self._resolved_transform_source(data)
    if self._should_compute_geospatial(resolved_parent, resolved_child, transform_source):
      self._apply_geospatial_to_validated(data, resolved_parent, resolved_child)

  def _can_omit_remote_mqtt_password(self, child_type, data):
    """Allow keeping the stored password on partial updates of an existing remote child."""
    if child_type != 'remote' or 'mqtt_password' in data:
      return False
    if self.instance is None or self.instance.child_type != 'remote':
      return False
    return True

  def _resolved_child_type(self, data):
    child_type = data.get('child_type')
    if child_type is None and self.instance is not None:
      return self.instance.child_type
    return child_type

  def _required_fields_for(self, child_type, data):
    required = list(self.REQUIRED_FIELDS.get(child_type, []))
    if self._can_omit_remote_mqtt_password(child_type, data):
      return [field for field in required if field != 'mqtt_password']
    return required

  def _reject_type_duplicates(self, child_type, data):
    parent = data.get('parent')
    if not parent:
      return
    if child_type == 'remote' and data.get('remote_child_id'):
      self._reject_self_or_duplicate('remote_child_id', data['remote_child_id'], parent)
    if child_type == 'local' and data.get('child'):
      self._reject_self_or_duplicate('child', data['child'], parent)

  def validate(self, data):
    child_type = self._resolved_child_type(data)
    required = self._required_fields_for(child_type, data)
    missing = [field for field in required if not data.get(field)]
    if missing:
      raise serializers.ValidationError({field: "required" for field in missing})

    self._reject_type_duplicates(child_type, data)
    self._apply_geospatial_if_needed(data, data.get('parent'), data.get('child'))
    return data

  def create_update(self, validated_data, instance=None):
    is_update = instance is not None
    parent_scene = validated_data.get('parent')

    cache_fields = {'cached_tripwires', 'cached_rois', 'cached_sensors'}
    if is_update and set(validated_data.keys()).issubset(cache_fields):
      update_values = {k: validated_data[k] for k in validated_data.keys()}
      ChildScene.objects.filter(pk=instance.pk).update(**update_values)
      for key, value in update_values.items():
        setattr(instance, key, value)
      transaction.on_commit(sendUpdateCommand)
      return instance

    # For partial updates, inherit current type from instance
    effective_child_type = validated_data.get('child_type')
    if is_update and effective_child_type is None:
      effective_child_type = instance.child_type

    if is_update:
      if effective_child_type == "remote":
        # Keep remote fields intact; just ensure local child FK is null
        validated_data['child'] = None
      else:
        # Local child: clear remote-only fields
        validated_data['child_name'] = None
        validated_data['host_name'] = None
        validated_data['mqtt_username'] = None
        validated_data['mqtt_password'] = None
        validated_data['remote_child_id'] = None
        if instance.child and parent_scene is not None:
          SceneSerializer.check_circular_dependency(parent_scene, instance.child)
      return super().update(instance, validated_data)

    if effective_child_type == "local" and validated_data.get('child'):
      SceneSerializer.check_circular_dependency(parent_scene, validated_data['child'])

    return super().create(validated_data)

  def create(self, validated_data):
    return self.create_update(validated_data)

  def update(self, instance, validated_data):
    return self.create_update(validated_data, instance)

  class Meta:
    model = ChildScene
    fields = ['uid', 'child_type', 'transform', 'name', 'remote_child_id', \
          'child', 'parent', 'host_name', 'child_name', 'child_size_m', \
          'mqtt_username', 'mqtt_password', 'retrack', 'transform_type', \
          'cached_rois', 'cached_tripwires', 'cached_sensors', \
          'transform_source', \
          'transform1', 'transform2', 'transform3', 'transform4', \
          'transform5', 'transform6', 'transform7', 'transform8', \
          'transform9', 'transform10', 'transform11', 'transform12', \
          'transform13', 'transform14', 'transform15', 'transform16']
    validators = []

class CalibrationMarkerSerializer(NonNullSerializer):

  def create_update(self, validated_data, instance=None):
    is_update = instance is not None
    if not is_update:
      instance = super().create(validated_data)
    else:
      super().update(instance, validated_data)
    return instance

  def create(self, validated_data):
    return self.create_update(validated_data)

  def update(self, instance, validated_data):
    return self.create_update(validated_data, instance)

  class Meta:
    model = CalibrationMarker
    fields = ['marker_id', 'apriltag_id', 'dims', 'scene']

class SceneImportSerializer(serializers.Serializer):
  zipFile = serializers.FileField()
  restore_ids = serializers.BooleanField(default=False)
  reuse_existing = serializers.BooleanField(default=False)
  remote_credentials = serializers.FileField(required=False, write_only=True)

  def validate_remote_credentials(self, value):
    if value.size > 1024 * 1024:
      raise serializers.ValidationError("Credentials file exceeds 1 MiB")
    try:
      data = json.load(value)
      if not isinstance(data, dict):
        raise ValueError
      return {str(UUID(key)): credentials for key, credentials in data.items()}
    except (ValueError, TypeError, UnicodeDecodeError):
      raise serializers.ValidationError("Expected a JSON object keyed by remote scene UUID")

  def validate_zipFile(self, value):
    if not value.name.endswith(".zip"):
      raise serializers.ValidationError("Only .zip files are allowed")
    return value

  class Meta:
    model = SceneImport
