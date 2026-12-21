# SPDX-FileCopyrightText: (C) 2021 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import os
import socket
import traceback
import uuid
import zipfile
from functools import partial
import requests

import numpy as np
import paho.mqtt.client as mqtt
from PIL import Image

from django.core.validators import FileExtensionValidator, MinValueValidator, MaxValueValidator
from django.db import models, transaction
from django.db.models import Q
from django.db.models.signals import post_delete, pre_delete
from django.dispatch import receiver
from django.conf import settings
from django.contrib.sessions.models import Session
from django.contrib.auth.models import User
from django.utils.text import get_valid_filename
from django.core.files.base import ContentFile
from django.core.files import File

from scene_common.camera import Camera as ScenescapeCamera, CameraPose as ScenescapeCameraPose
from scene_common.geometry import Region as ScenescapeRegion, Tripwire as ScenescapeTripwire
from scene_common.glb_top_view import generateOrthoView, getMeshSize
from scene_common.mesh_util import extractMeshFromGLB, extractMeshFromPointCloud
from scene_common.mqtt import PubSub
from scene_common.options import *
from scene_common.scene_model import SceneModel as ScenescapeScene
from scene_common.scenescape import SceneLoader
from scene_common.timestamp import get_epoch_time
from manager.validators import (
  SCENE_NAME_DB_PATTERN, validate_map_file, validate_glb, validate_map_corners_lla, validate_scene_name)
from manager.fields import ListField
from manager.glb_composite import glbOffsetFromBaseMap, hybridThumbnail, isHybridView

from scene_common import log

# FIXME - when entire app has transitioned to using APIs
# move this definition to views.py
def sendUpdateCommand(scene_id=None, camera_data=None, camera_config_update=None):
  """Notify other services of a committed change.

  Runs in transaction.on_commit, so the data is already saved; a failure here is
  logged instead of raised, otherwise the request returns HTTP 500 for a saved change.
  """
  try:
    _publishUpdateCommand(scene_id=scene_id, camera_data=camera_data, camera_config_update=camera_config_update)
  except Exception as e:  # MQTT/TLS/HTTP errors vary; none may fail a committed save
    log.error("Unable to send update command after commit: %s", e)

def _publishUpdateCommand(scene_id=None, camera_data=None, camera_config_update=None):
  broker = os.environ.get("BROKER")
  auth = os.environ.get("BROKERAUTH")
  rootcert = os.environ.get("BROKERROOTCERT")
  autocalibration = os.environ.get("AUTOCALIBRATION")
  if rootcert is None:
    rootcert = "/run/secrets/certs/scenescape-ca.pem"
  cert = os.environ.get("BROKERCERT")
  if broker is None:
    return
  try:
    client = PubSub(auth, cert, rootcert, broker)
    client.connect()
  except (socket.gaierror, ConnectionRefusedError) as e:
    log.error("Unable to connect: %s", e)
    return

  if scene_id:
    client.publish(PubSub.formatTopic(PubSub.CMD_SCENE_UPDATE, scene_id = scene_id), "update")
    url = f"https://{autocalibration}/v1/scenes/{scene_id}/registration"
    headers = {
      "Content-Type": "application/json"
    }
    try:
      response = requests.patch(url, headers=headers, verify=rootcert, timeout=10)
      log.info("Status code: %s", response.status_code)
      try:
        log.info("Response: %s", response.json())
      except ValueError:
        log.info("Non-JSON response: %s", response.text)
    except requests.exceptions.RequestException as e:
      log.warning("Failed to send update command to autocalibration service: %s", e)

  if camera_data:
    client.publish(PubSub.formatTopic(PubSub.CMD_KUBECLIENT), json.dumps(camera_data), qos=2)
  if camera_config_update:
    publishCameraConfigUpdate(client, camera_config_update)
  msg = client.publish(PubSub.formatTopic(PubSub.CMD_DATABASE), "update", qos=1)
  if not msg.is_published() and msg.rc == mqtt.MQTT_ERR_SUCCESS:
    client.loopStart()
    msg.wait_for_publish()
    client.loopStop()
  return

def publishCameraConfigUpdate(client, camera_config_update):
  """Publish calibration invalidation only for a topic-safe camera identity."""
  try:
    topic = PubSub.formatTopic(
      PubSub.CMD_CAMERA_CONFIG, camera_id=camera_config_update['camera_id'])
  except (TypeError, ValueError) as e:
    log.warning(f"Skipping camera configuration invalidation: {e}")
  else:
    client.publish(topic, json.dumps({
      'calibration_version': camera_config_update['calibration_version']
    }), qos=1)

def invalidate_scene_cache(current_scene, old_scene=None):
  """Invalidate SceneLoader cache for given scenes."""
  if current_scene:
    SceneLoader.removeScene(current_scene.name)
  if old_scene:
    SceneLoader.removeScene(old_scene.name)
  return

def sanitizeZipPath(instance, filename):
  """! Sanitize the filename, remove any existing file, and return a safe path under MEDIA_ROOT."""
  safe_filename = get_valid_filename(os.path.basename(filename))
  full_path = os.path.join(settings.MEDIA_ROOT, safe_filename)
  os.makedirs(settings.MEDIA_ROOT, exist_ok=True)
  if os.path.exists(full_path):
    os.remove(full_path)
  return safe_filename

class FailedLogin(models.Model):
  ip = models.GenericIPAddressField(null=True)
  delay = models.FloatField(default=0.0)

  class Meta:
    db_table = "db_failedlogin_entry"
    verbose_name = "FailedLogin Entry"
    verbose_name_plural = "FailedLogin Entries"

class UserSession(models.Model):
  user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
  session = models.OneToOneField(Session, on_delete=models.CASCADE)

class SceneImport(models.Model):
  zipFile = models.FileField(null=True, upload_to=sanitizeZipPath, blank=False, editable=True)

class Scene(models.Model):

  DEFAULT_MESH_ROTATION = 90.0

  id = models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True)
  name = models.CharField(max_length=200, unique=True, validators=[validate_scene_name])
  map_type = models.CharField("Map Type", max_length=20, choices=MAP_TYPE_CHOICES, default='map_upload', null=True)
  thumbnail = models.ImageField(default=None, null=True, editable=False)
  map = models.FileField("Scene map as .glb or .ply or image or .zip or video", default=None, null=True, blank=True,
                            validators=[FileExtensionValidator(["glb","png","jpeg","jpg","zip","ply","mp4",
                            "mov", "mkv", "webm", "avi"]),
                                        validate_map_file])
  map_contributor = models.CharField(
    "Scene map last contributor", max_length=200, default="", blank=True)
  # Which recorded source Scene.map mirrors; null for maps without a recorded source.
  default_source_map = models.ForeignKey(
    "SceneSourceMap", null=True, blank=True, on_delete=models.SET_NULL,
    related_name="+", editable=False)
  scale = models.FloatField("Pixels per meter", default=None, null=True, blank=True,
                            validators=[MinValueValidator(5e-324)])
  # World coordinates of the map image's bottom-left corner.
  map_origin_x = models.FloatField("Map image origin X (meters)", default=0.0, editable=False)
  map_origin_y = models.FloatField("Map image origin Y (meters)", default=0.0, editable=False)
  use_tracker = models.BooleanField("Use tracker", choices=BOOLEAN_CHOICES, default=True, blank=True)
  rotation_x = models.FloatField("X Rotation (degrees)", default=0.0, null=True, blank=False)
  rotation_y = models.FloatField("Y Rotation (degrees)", default=0.0, null=True, blank=False)
  rotation_z = models.FloatField("Z Rotation (degrees)", default=0.0, null=True, blank=False)
  translation_x = models.FloatField("X Translation (meters)", default=0.0,
                                    null=True, blank=False)
  translation_y = models.FloatField("Y Translation (meters)", default=0.0,
                                    null=True, blank=False)
  translation_z = models.FloatField("Z Translation (meters)", default=0.0,
                                    null=True, blank=False)
  scale_x = models.FloatField("X Scale", default=1.0, null=True, blank=False)
  scale_y = models.FloatField("Y Scale", default=1.0, null=True, blank=False)
  scale_z = models.FloatField("Z Scale", default=1.0, null=True, blank=False)
  map_processed = models.DateTimeField("Last Processed at", null=True, editable=False)
  output_lla = models.BooleanField("Output geospatial coordinates", choices=BOOLEAN_CHOICES, default=False, null=True)
  map_corners_lla = models.JSONField("Geospatial coordinates of the four map corners in JSON format",
                                      default=None, null=True, blank=True, validators=[validate_map_corners_lla],
                                      help_text=(
                                        "Provide the array of four map corners geospatial coordinates (lat, long, alt).\n"
                                        "Required only if 'Output geospatial coordinates' is set to `Yes`.\n"
                                        "Expected order: starting from the bottom-left corner, either counterclockwise "
                                        "or clockwise.\nExpected JSON format: "
                                        "'[ [lat1, lon1, alt1], [lat2, lon2, alt2], [lat3, lon3, alt3], [lat4, lon4, alt4] ]'"))
  # Geospatial map settings
  geospatial_provider = models.CharField("Geospatial Map Provider", max_length=20,
                                        choices=GEOSPATIAL_PROVIDERS,
                                        default='google', null=True, blank=True,
                                        help_text="The map provider used for geospatial maps (google or mapbox)")
  map_zoom = models.FloatField("Map Zoom Level", default=15.0, null=True, blank=True,
                              validators=[MinValueValidator(0.0)],
                              help_text="Zoom level for the geospatial map view")
  map_center_lat = models.FloatField("Map Center Latitude", default=None, null=True, blank=True,
                                    help_text="Center latitude for the geospatial map view")
  map_center_lng = models.FloatField("Map Center Longitude", default=None, null=True, blank=True,
                                    help_text="Center longitude for the geospatial map view")
  map_bearing = models.FloatField("Map Bearing/Rotation (degrees)", default=0.0, null=True, blank=True,
                                 help_text="Rotation angle for the geospatial map view in degrees")
  trs_matrix = models.JSONField(
    "Transformation matrix (Translation, Rotation, Scale) coordinates to LLA (Latitude, Longitude, Altitude)",
    default=None, null=True, blank=True, editable=False,
    help_text="4x4 transformation matrix (translation-rotation-scale) stored as JSON [[...], [...], [...], [...]]"
  )
  # OSM ways cache (raw ohsome query result, reused across ROI generation
  # clicks so we don't re-hit the OSM API unless the bbox below is stale).
  osm_ways_cache = models.JSONField(
    "Cached OpenStreetMap way geometries for this scene",
    default=None, null=True, blank=True, editable=False,
    help_text="Cached raw OSM way geometries fetched for this scene's map corners bounding box"
  )
  # Bounding box used to fetch osm_ways_cache: [south, west, north, east].
  # Not cleared on edit; build_roi_previews() compares it against the scene's
  # current map_corners_lla and refetches if they no longer match.
  osm_ways_cache_bbox = models.JSONField(
    "Cached bounding box for OSM ways query",
    default=None, null=True, blank=True, editable=False,
    help_text="Bounding box [south, west, north, east] used to fetch osm_ways_cache; "
              "stale once it no longer matches the scene's map corners"
  )
  # GLB alignment fields for geospatial scenes
  use_glb_map = models.BooleanField(
    default=False, editable=False,
    help_text='Whether the GLB is currently applied (True) or the snapshot is active (False)'
  )
  base_map = models.FileField(
    null=True, blank=True, editable=False, upload_to='base_maps/',
    help_text='Snapshot image saved when GLB is applied'
  )
  base_scale = models.FloatField(
    null=True, blank=True, editable=False,
    help_text='Snapshot scale (px/m) saved when GLB is applied'
  )
  base_map_corners_lla = models.JSONField(
    null=True, blank=True, default=None, editable=False,
    help_text='Snapshot map corners (invariant frame) saved when GLB is applied'
  )
  camera_calibration = models.CharField("Calibration Type", max_length=20, choices=CALIBRATION_CHOICES, default=MANUAL)
  polycam_data = models.FileField(blank=True, null=True, validators=[FileExtensionValidator(["zip"])])
  dataset_dir = models.CharField(blank=True, max_length=200, editable=False)
  output_dir = models.CharField(blank=True, max_length=200, editable=False)
  output = models.CharField(null=True, blank=True, max_length=500, editable=False)
  retrieval_conf = models.JSONField(null=True, blank=True, editable=False)
  global_descriptor_file = models.FileField(blank=True, null=True,
                                            validators=[FileExtensionValidator(["h5"])],
                                            editable=False)
  number_of_localizations = models.IntegerField(
    verbose_name="Number Of Localizations", default=50, null=True, blank=True)
  global_feature = models.CharField(
    verbose_name="Global Feature Matching Algorithm", max_length=200,
    default="netvlad", blank=True)
  def _getDefaultSiftDict():
    return {"sift": dict()}
  local_feature = models.JSONField(default=_getDefaultSiftDict, null=True, blank=True)
  def _getDefaultNnRatioDict():
    return {"NN-ratio": dict()}
  matcher = models.JSONField(default=_getDefaultNnRatioDict, null=True, blank=True)
  minimum_number_of_matches = models.IntegerField(
    verbose_name="Minimum Number Of Matches", default=20, null=True, blank=True)
  polycam_hash = models.CharField(null=True, blank=True, max_length=100,
                  editable=False)
  apriltag_size = models.FloatField("AprilTag Size (meters)", max_length=10, default=0.162, null=True, blank=True)
  regulated_rate = models.FloatField("Regulate Rate (Hz)", default=30, blank=True, validators=[MinValueValidator(0.001)])
  external_update_rate = models.FloatField("Max External Update Rate (Hz)", default=30, blank=True, validators=[MinValueValidator(0.001)])
  inlier_threshold = models.FloatField("Feature Match Confidence Threshold", default=0.5, blank=True, validators=[MinValueValidator(0.0)])

  class Meta:
    constraints = [
      models.CheckConstraint(
        check=(
          models.Q(name__regex=SCENE_NAME_DB_PATTERN)
          & ~models.Q(name__startswith='.')
          & ~models.Q(name__contains='..')
        ),
        name="%(app_label)s_%(class)s_valid_name",
      ),
    ]

  def __str__(self):
    return self.name

  def __init__(self, *args, **kwargs):
    super().__init__(*args, **kwargs)
    self._original_map = self.map.name
    self._original_scale = self.scale
    self._original_rotation_x = self.rotation_x
    self._original_rotation_y = self.rotation_y
    self._original_rotation_z = self.rotation_z
    self._original_translation_x = self.translation_x
    self._original_translation_y = self.translation_y
    self._original_translation_z = self.translation_z
    self._original_mesh_scale = (self.scale_x, self.scale_y, self.scale_z)
    self._original_calibration_mode = self.camera_calibration
    self._original_polycam_data = self.polycam_data
    self._original_matcher = self.matcher
    self._original_num_of_localization = self.number_of_localizations
    self._original_global_feature = self.global_feature
    self._original_local_feature = self.local_feature
    self._original_min_num_of_matches = self.minimum_number_of_matches
    self._original_apriltag_size = self.apriltag_size
    self._original_inlier_threshold = self.inlier_threshold
    self._original_use_glb_map = self.use_glb_map
    # Flag to indicate if mesh is from generateMesh flow (already aligned by mapping service)
    self._from_generate_mesh = False
    return

  def changedCalibrationParams(self):
    return self._original_calibration_mode != self.camera_calibration or \
            self._original_matcher != self.matcher or \
            self._original_num_of_localization != self.number_of_localizations or \
            self._original_global_feature != self.global_feature or \
            self._original_local_feature != self.local_feature or \
            self._original_min_num_of_matches != self.minimum_number_of_matches or \
            self._original_scale != self.scale or \
            self._original_apriltag_size != self.apriltag_size or \
            self._original_inlier_threshold != self.inlier_threshold

  def regenerateThumbnail(self):
    from manager.services.scene_map import map_pose_changed
    return map_pose_changed(
      self,
      self._original_map,
      {
        "mesh_scale": self._original_mesh_scale,
        "rotation_x": self._original_rotation_x,
        "rotation_y": self._original_rotation_y,
        "rotation_z": self._original_rotation_z,
        "translation_x": self._original_translation_x,
        "translation_y": self._original_translation_y,
        "translation_z": self._original_translation_z,
      },
    )

  def autoAlignSceneMap(self, rotation_x=DEFAULT_MESH_ROTATION):
    """! Rotate the glb about X by rotation_x and translate to first
      quadrant. This is only executed for direct GLB file uploads,
      not for meshes generated by the generateMesh flow (which are
      already aligned by the mapping service).

      @param  rotation_x  X rotation in degrees. The default converts y-up
                          input; pass 0.0 for z-up input.
      @return  (width, height, depth) of the aligned mesh in metres, or None
               when no alignment was performed
    """
    # Skip alignment if mesh is from generateMesh flow (already aligned by mapping service)
    if getattr(self, '_from_generate_mesh', False) or getattr(self, '_explicit_mesh_transform', False):
      return None

    if self.map and os.path.splitext(self.map.path)[1].lower() == ".glb":
      self.rotation_x = rotation_x
      self.rotation_y = 0.0
      self.rotation_z = 0.0
      mesh, _ = extractMeshFromGLB(self.map.path, rotation=np.array([self.rotation_x, self.rotation_y, self.rotation_z]))
      width, height, depth = getMeshSize(mesh)
      self.translation_x = width/2
      self.translation_y = height/2
      self.translation_z = depth/2
      return width, height, depth
    return None

  def resetRotation(self):
    self.rotation_x = 0.0
    self.rotation_y = 0.0
    self.rotation_z = 0.0
    return

  def resetTranslation(self):
    self.translation_x = 0.0
    self.translation_y = 0.0
    self.translation_z = 0.0
    return

  def frameCornersLLA(self):
    """Return the invariant (non-GLB) map frame corners.

    For geospatial scenes with a GLB applied, returns base_map_corners_lla
    (the snapshot frame, preserved while the GLB replaces map_corners_lla).
    Otherwise map_corners_lla is the frame: the snapshot may predate a corners edit.
    For non-geospatial scenes, returns map_corners_lla.
    """
    if self.map_type == 'geospatial_map' and self.use_glb_map and self.base_map_corners_lla:
      return self.base_map_corners_lla
    return self.map_corners_lla

  def mapOrigin(self):
    """Local (x, y) of the bottom-left corner of the 2D map image.

    The image of an applied GLB starts at the model's own corner, which is offset from the
    frame origin because the model is placed inside the frame. Regions, cameras and sensors
    are stored in the frame, so the 2D views add this offset to image coordinates.
    A hybrid scene's image is the base map with the GLB drawn in its grid, so it starts at
    the frame origin.
    """
    if isHybridView(self):
      return [0.0, 0.0]
    if not (self.use_glb_map and self.base_map_corners_lla and self.map_corners_lla):
      return [0.0, 0.0]
    return glbOffsetFromBaseMap(self)

  def resetMapOrigin(self):
    self.map_origin_x = 0.0
    self.map_origin_y = 0.0
    return

  def saveThumbnail(self):
    previous_thumbnail = self.thumbnail.name if self.thumbnail else ''
    if isHybridView(self):
      img_data, pixels_per_meter = hybridThumbnail(self)
      origin = (0.0, 0.0)
    else:
      img_data, pixels_per_meter, origin = generateOrthoView(self, self.map.path)
    self.scale = pixels_per_meter
    self.map_origin_x, self.map_origin_y = origin
    img = Image.fromarray(np.uint8(img_data))
    with ContentFile(b'') as imgfile:
      img.save(imgfile, format='PNG')
      self.thumbnail.save(self.name + '_2d.png', imgfile, save=False)
    if previous_thumbnail and previous_thumbnail != self.thumbnail.name:
      # On commit only: a rollback restores the row, which still needs the old file
      transaction.on_commit(partial(
        delete_unreferenced_mapping_file, self.thumbnail.storage, previous_thumbnail,
        self._state.db or "default"))
    return

  def replaceMapFromZip(self, glb_from_zip):
    try:
      with zipfile.ZipFile(glb_from_zip.path, 'r') as zf:
        base_file_name = zf.namelist()[0].split("/")[0]
        glb_content = zf.read(os.path.join(base_file_name, "raw.glb"))
        self.map.save(f"{self.name}.glb", ContentFile(glb_content), save=False)
    except KeyError as e:
      log.info(f"Using old map file {self.map.path} as glb not found in zip file {glb_from_zip.name}.")

  def refreshMapMedia(self):
    if not self.map:
      self.thumbnail = None
      self.map_processed = None
      self.resetMapOrigin()
      return
    ext = os.path.splitext(self.map.path)[1].lower()
    if ext == ".ply":
      glb_file = extractMeshFromPointCloud(self.map.path)
      with open(glb_file, 'rb') as f:
        self.map.save(os.path.basename(glb_file), File(f), save=False)
      self.saveThumbnail()
    elif ext == ".glb":
      # Note: autoAlignSceneMap() only performs alignment for uploaded GLB files.
      # For generated meshes (_from_generate_mesh == True) and explicit transforms
      # (_explicit_mesh_transform == True) autoAlignSceneMap() returns early.
      # Only auto-align if a new GLB file was uploaded
      if self._original_map != self.map:
        self.autoAlignSceneMap()
      self.saveThumbnail()
    else:
      self.thumbnail = None
      self.resetRotation()
      self.resetTranslation()
      self.resetMapOrigin()

  def _syncGlbSnapshotOnMapChange(self):
    """Keep GLB snapshot state consistent when a geospatial scene's map changes."""
    if self.map_type != 'geospatial_map':
      return
    if self._original_use_glb_map and not self.use_glb_map:
      # GLB unapplied: the restored snapshot frame is the corners now in effect,
      # even when the map filename did not change.
      self._adoptMapCornersAsBaseFrame()
      return
    if self._original_map == self.map:
      return
    if self.use_glb_map and self._mapFileExtension() != '.glb':
      self._dropGlbForNonGlbMap()
    elif not self.use_glb_map and self.map_corners_lla:
      # New non-GLB snapshot saved: update base frame
      self.base_map_corners_lla = self.map_corners_lla

  def _adoptMapCornersAsBaseFrame(self):
    if self.map_corners_lla:
      self.base_map_corners_lla = self.map_corners_lla

  def _mapFileExtension(self):
    return os.path.splitext(self.map.name)[1].lower() if self.map else ''

  def _dropGlbForNonGlbMap(self):
    # New non-GLB map uploaded while GLB is applied: swap out the GLB
    if self.base_map and self.base_map.name:
      # On commit only: a rollback restores the row, which still needs the old file
      transaction.on_commit(partial(
        delete_unreferenced_mapping_file, self.base_map.storage, self.base_map.name,
        self._state.db or "default"))
    self.use_glb_map = False
    self.base_map = None
    self.base_scale = None
    self.base_map_corners_lla = self.map_corners_lla
    self.resetRotation()
    self.resetTranslation()
    self.glb_layers.update(enabled=False)

  def _invalidateMapState(self, glb_from_zip):
    # FieldFile equality is name-based; detect same-name uploads before storage saves them.
    map_reuploaded = bool(self.map) and getattr(self.map, '_committed', True) is False
    map_changed = self._original_map != self.map or map_reuploaded or bool(glb_from_zip)
    if map_changed:
      self.default_source_map_id = None
    if self.changedCalibrationParams() or map_changed:
      self.map_processed = None

  def _storeMapArchiveReference(self, glb_from_zip, map_zip_upload):
    if not map_zip_upload:
      return glb_from_zip
    self.polycam_data = self.map.name
    type(self).objects.filter(pk=self.pk).update(polycam_data=self.map.name)
    return self.polycam_data

  def save(self, *args, **kwargs):
    updated_scene = self.id
    send_update_command = kwargs.pop("send_update_command", True)
    self.dataset_dir = f"{os.getcwd()}/datasets/{self.name}"
    self.output_dir = f"{os.getcwd()}/datasets/{self.name}/output_dir"
    try:
      glb_from_zip = None
      map_zip_upload = False
      # use glb from zip uploaded in map and copy zip to polycam data
      if (self._original_map != self.map) and \
                      os.path.splitext(self.map.name)[1].lower() == ".zip":
        self.polycam_data = self.map.name
        glb_from_zip = self.polycam_data
        map_zip_upload = True
        self.camera_calibration = MARKERLESS
      # use glb from zip uploaded in polycam data
      if (self._original_polycam_data != self.polycam_data):
        glb_from_zip = self.polycam_data

      self._invalidateMapState(glb_from_zip)
      self._syncGlbSnapshotOnMapChange()
      super().save(*args, **kwargs)
      glb_from_zip = self._storeMapArchiveReference(glb_from_zip, map_zip_upload)

      if glb_from_zip:
        self.replaceMapFromZip(glb_from_zip)
        self.autoAlignSceneMap()
      if self.regenerateThumbnail() or glb_from_zip:
        self.refreshMapMedia()
        super().save(*args, **kwargs)
    except FileNotFoundError as e:
      log.error(f"Failed to save scene , {str(e)}")

    if send_update_command:
      transaction.on_commit(lambda: sendUpdateCommand(scene_id=updated_scene))
    self._refreshGeospatialChildLinks()
    return

  def _refreshGeospatialChildLinks(self):
    """Recompute geospatial child poses after map / corners / scale changes."""
    from manager.geospatial_child_link import refresh_geospatial_links_for_scene
    refresh_geospatial_links_for_scene(self)
    return

  def notifyDbUpdate(self):
    transaction.on_commit(sendUpdateCommand)
    return

  def delete(self, *args, **kwargs):
    super(Scene, self).delete(*args, **kwargs)
    transaction.on_commit(sendUpdateCommand)
    return

  def roiJSON(self):
    jdata = []
    for region in self.regions.all():
      rdict = {'title': region.name, 'points': [], 'uuid':str(region.uuid),
               'volumetric': region.volumetric, 'height': region.height, 'buffer_size': region.buffer_size,
               'type': region.roi_type}
      thresholds, range_max = region.get_sectors()
      rdict['sectors'] = {'thresholds':thresholds, 'range_max':range_max}

      # provide points in the right order, so ROI polygon is formed properly
      for point in region.points.all().order_by('sequence', 'id'):
        # FIXME - UI should be handling scaling
        rdict['points'].append([point.x, point.y])
      jdata.append(rdict)
    return json.dumps(jdata)

  def tripwireJSON(self):
    jdata = []
    for tripwire in self.tripwires.all():
      rdict = {'title': tripwire.name, 'points': [], 'uuid':str(tripwire.uuid),
               'type': tripwire.tripwire_type}
      for point in tripwire.points.all().order_by('sequence', 'id'):
        # FIXME - UI should be handling scaling
        rdict['points'].append([point.x, point.y])
      jdata.append(rdict)
    return json.dumps(jdata)

  @property
  def scenescapeScene(self):
    mScene = SceneLoader.sceneWithName(self.name)
    if not mScene:
      mScene = ScenescapeScene(self.name, self.map.path if self.map else None, self.scale)
      mScene.use_tracker = self.use_tracker
      mScene.output_lla = self.output_lla
      mScene.map_corners_lla = self.map_corners_lla
      mScene.mesh_translation = [self.translation_x, self.translation_y, self.translation_z]
      mScene.mesh_rotation = [self.rotation_x, self.rotation_y, self.rotation_z]
      try:
        self.scenescapeSceneUpdateSensors(mScene)
        self.scenescapeSceneUpdateRegions(mScene)
        SceneLoader.addScene(mScene)
      except:
        traceback.print_exc()
    return mScene

  @staticmethod
  def _cameraRuntimeInfo(cam, mScene):
    """Build runtime camera payload for ScenescapeCamera construction."""
    sInfo = cam.transformation
    sInfo['pose_locked'] = cam.pose_locked
    sInfo['pose_provenance'] = cam.poseProvenance

    if cam.intrinsics_fx != None and cam.intrinsics_fy != None \
       and cam.intrinsics_cx != None and cam.intrinsics_cy != None:
      sInfo['intrinsics'] = [cam.intrinsics_fx, cam.intrinsics_fy,
                             cam.intrinsics_cx, cam.intrinsics_cy]
    elif cam.intrinsics_fx != None:
      sInfo['intrinsics'] = [cam.intrinsics_fx]
      if cam.intrinsics_fy != None:
        sInfo['intrinsics'].append(cam.intrinsics_fy)

    if cam.distortion_k1 != None and cam.distortion_k2 != None \
       and cam.distortion_p1 != None and cam.distortion_p2 != None \
       and cam.distortion_k3 != None:
      sInfo['distortion'] = [cam.distortion_k1, cam.distortion_k2,
                             cam.distortion_p1, cam.distortion_p2, cam.distortion_k3]

    # Propagate scene map scale for the RANSAC map-ppm heuristic (see
    # scaled_reprojection_threshold_px); not camera-resolution scaling.
    if getattr(mScene, 'scale', None) is not None and 'pixels per meter' not in sInfo:
      sInfo['pixels per meter'] = mScene.scale
    return sInfo

  def scenescapeSceneUpdateSensors(self, mScene, force=False):
    # print("Updating sensors")
    for sensor in self.sensor_set.all():
      if sensor.type == "camera" and (force or sensor.sensor_id not in mScene.cameras):
        cam = sensor.cam

        if cam.transforms is None:
          continue

        sInfo = self._cameraRuntimeInfo(cam, mScene)
        mScene.cameras[sensor.sensor_id] = ScenescapeCamera(
            sensor.sensor_id, sInfo, resolution=(cam.width, cam.height))
    return

  def createScenescapeRegion(self, existing, region):
    info = {'area': "poly"}
    if hasattr(region, 'area'):
      info['area'] = region.area

    if getattr(region, 'map_x', None) is not None:
      info['center'] = (region.map_x, region.map_y)
    if getattr(region, 'radius', None) is not None:
      info['radius'] = region.radius

    # Pass singleton_type from database to runtime for singleton sensors
    if hasattr(region, 'singleton_type'):
      info['singleton_type'] = region.singleton_type

    uiPoints = region.points.all().order_by('sequence', 'id')
    if len(uiPoints):
      info['points'] = [(pt.x, pt.y) for pt in uiPoints]
    elif info['area'] == "poly":
      return

    if hasattr(region, 'sensor_id'):
      region_id = region.sensor_id
    else:
      region_id = region.name
    if region_id in existing:
      existing[region_id].updatePoints(info)
      return

    uuid = getattr(region, 'uuid', region_id)
    existing[region_id] = ScenescapeRegion(uuid, region_id, info)
    return

  def scenescapeSceneUpdateRegions(self, mScene):
    oldRegions = list(mScene.regions.keys())
    for region in self.regions.all():
      self.createScenescapeRegion(mScene.regions, region)

    newRegions = list(mScene.regions.keys())
    delRegions = list(set(oldRegions) - set(newRegions))
    for k in delRegions:
      mScene.regions.pop(k)

    oldTripwires = list(mScene.tripwires.keys())
    info = {}
    for tripwire in self.tripwires.all():
      uiPoints = tripwire.points.all().order_by('sequence', 'id')
      if len(uiPoints) == 0:
        continue

      info['points'] = [(pt.x, pt.y) for pt in uiPoints]
      if tripwire.name in mScene.tripwires:
        mScene.tripwires[tripwire.name].updatePoints(info)
      else:
        mScene.tripwires[tripwire.name] = ScenescapeTripwire(tripwire.uuid, tripwire.name, info)

    newTripwires = list(mScene.tripwires.keys())
    delTripwires = list(set(oldTripwires) - set(newTripwires))
    for k in delTripwires:
      mScene.tripwires.pop(k)

    oldSensors = list(mScene.sensors.keys())
    for sensor in self.sensor_set.all():
      if sensor.type != "generic":
        continue

      sensor = SingletonSensor.objects.get(pk=sensor.id)
      self.createScenescapeRegion(mScene.sensors, sensor)

    newSensors = list(mScene.sensors.keys())
    delSensors = list(set(oldSensors) - set(newSensors))
    for k in delSensors:
      mScene.sensors.pop(k)
    return

  def wssConnection(self):
    log.info("Getting wss connection string.")
    return "wss://localhost/mqtt"


class MeshGenerationRequest(models.Model):
  """Idempotency record for mapping-service mesh jobs (keyed by request_id)."""

  STATE_IN_PROGRESS = "in_progress"
  STATE_COMPLETE = "complete"
  STATE_FAILED = "failed"
  STATE_CHOICES = (
    (STATE_IN_PROGRESS, "In progress"),
    (STATE_COMPLETE, "Complete"),
    (STATE_FAILED, "Failed"),
  )

  request_id = models.CharField(max_length=128, primary_key=True)
  scene = models.ForeignKey(
    Scene, on_delete=models.CASCADE, related_name="mesh_generation_requests"
  )
  state = models.CharField(
    max_length=32, choices=STATE_CHOICES, default=STATE_IN_PROGRESS
  )
  replace_glb = models.BooleanField(
    default=False,
    help_text="The user confirmed replacing the GLB applied when the job started"
  )
  created_at = models.DateTimeField(auto_now_add=True)
  updated_at = models.DateTimeField(auto_now=True)

  def __str__(self):
    return f"{self.request_id} ({self.state})"


def source_map_upload_to(instance, filename):
  return f"source-maps/{instance.scene_id}/{instance.id}.glb"

def source_map_thumbnail_upload_to(instance, filename):
  return f"source-maps/{instance.scene_id}/{instance.id}_2d.png"

def mapping_artifact_upload_to(instance, filename):
  return f"mapping-artifacts/{instance.scene_id}/{instance.id}.zip"

def glb_layer_upload_to(instance, filename):
  return f"glb_maps/{instance.scene_id}/{instance.id}.glb"

class SceneSourceMap(models.Model):
  """The current mesh from one method; a new upload from that method replaces it."""

  USER_METHOD = "user"

  id = models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True)
  scene = models.ForeignKey(Scene, on_delete=models.CASCADE, related_name="source_maps")
  method = models.CharField(max_length=32, default=USER_METHOD)
  file = models.FileField(upload_to=source_map_upload_to, blank=True)
  thumbnail = models.ImageField(upload_to=source_map_thumbnail_upload_to, null=True, blank=True)
  sha256 = models.CharField(max_length=64)
  contributor = models.CharField(max_length=200, default="", blank=True)
  created = models.DateTimeField(auto_now_add=True)
  transform = models.JSONField(default=dict)

  class Meta:
    constraints = [
      models.UniqueConstraint(
        fields=["scene", "method"], name="unique_source_map_per_method"),
    ]

class SceneMappingArtifact(models.Model):
  """One method's current resume zip; a new upload replaces it."""

  id = models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True)
  scene = models.ForeignKey(
    Scene, on_delete=models.CASCADE, related_name="mapping_artifacts")
  method = models.CharField(max_length=32)
  bundle = models.FileField(upload_to=mapping_artifact_upload_to)
  sha256 = models.CharField(max_length=64)
  size = models.PositiveBigIntegerField()
  fiducials = models.JSONField(default=list)
  manifest = models.JSONField(default=dict, blank=True)
  created = models.DateTimeField(auto_now_add=True)
  contributor = models.CharField(max_length=200, default="", blank=True)

  class Meta:
    constraints = [
      models.UniqueConstraint(
        fields=["scene", "method"], name="unique_mapping_artifact_per_method"),
    ]

class GlbLayer(models.Model):
  """One GLB placed over a geospatial scene's flat base map; order is the merge order."""

  id = models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True)
  scene = models.ForeignKey(Scene, on_delete=models.CASCADE, related_name="glb_layers")
  file = models.FileField(upload_to=glb_layer_upload_to)
  name = models.CharField(max_length=100, blank=True, default="")
  anchor = models.JSONField(default=dict)
  enabled = models.BooleanField(default=False)
  order = models.PositiveSmallIntegerField()

  class Meta:
    ordering = ["order"]
    constraints = [
      models.UniqueConstraint(
        fields=["scene", "order"], name="unique_glb_layer_order_per_scene"),
    ]


def glb_preview_name(glb_name):
  """Storage name of the cached top-view preview that sits next to a stored GLB."""
  return f"{os.path.splitext(glb_name)[0]}_preview.png"


def remove_stored_file(storage, name):
  """Best-effort delete of a file from map storage; a failure is logged and the file is left behind."""
  try:
    storage.delete(name)
  except Exception as e:
    log.warning(f"Could not delete stored file {name}: {e}")


def delete_unreferenced_mapping_file(storage, name, using):
  scene_files = Q(map=name) | Q(thumbnail=name) | Q(base_map=name)
  if Scene.objects.using(using).filter(scene_files).exists():
    return
  if GlbLayer.objects.using(using).filter(file=name).exists():
    return
  if SceneSourceMap.objects.using(using).filter(Q(file=name) | Q(thumbnail=name)).exists():
    return
  if SceneMappingArtifact.objects.using(using).filter(bundle=name).exists():
    return
  if storage.exists(name):
    storage.delete(name)


@receiver(post_delete, sender=Scene)
@receiver(post_delete, sender=SceneSourceMap)
@receiver(post_delete, sender=SceneMappingArtifact)
@receiver(post_delete, sender=GlbLayer)
def delete_mapping_files_after_commit(sender, instance, using, **kwargs):
  """Cascade deletions must not remove shared files or survive a rollback."""
  fields = {
    Scene: ("map", "thumbnail", "base_map"),
    SceneSourceMap: ("file", "thumbnail"),
    SceneMappingArtifact: ("bundle",),
    GlbLayer: ("file",),
  }
  for field in fields[sender]:
    stored_file = getattr(instance, field)
    if stored_file:
      names = [stored_file.name]
      if sender is GlbLayer:
        names.append(glb_preview_name(stored_file.name))
      for name in names:
        transaction.on_commit(
          partial(delete_unreferenced_mapping_file, stored_file.storage, name, using),
          using=using,
        )


class ChildScene(models.Model):
  child = models.OneToOneField(Scene, default=None, null=True, blank=True,
                               on_delete=models.CASCADE, related_name="parent")
  child_name = models.CharField("Child Name", default=None, max_length=200, null=True, blank=True)
  remote_child_id = models.UUIDField("Remote Child ID", default=None, null=True, blank=True, unique=True)
  parent = models.ForeignKey(Scene, null=False, blank=False,
                             on_delete=models.CASCADE, related_name="children")
  child_type = models.CharField(default="local", max_length=15, blank=False)

  class Meta:
    constraints = [
      models.CheckConstraint(
        check=models.Q(child__isnull=False, child_name__isnull=True) | models.Q(child__isnull=True, child_name__isnull=False),
        name="%(app_label)s_%(class)s_either_child_or_child_name"
      ),
      models.UniqueConstraint(
        name="%(app_label)s_%(class)s_local_child_unique_relationships",
        fields=["child", "parent"],
      ),
      models.UniqueConstraint(
        name="%(app_label)s_%(class)s_remote_child_unique_relationships",
        fields=["child_name", "parent"],
      ),
      models.CheckConstraint(
        name="%(app_label)s_%(class)s_prevent_self_follow",
        check=~models.Q(child=models.F("parent")),
      ),
    ]

  transform1 = models.FloatField(default=1.0, null=True, blank=True)
  transform2 = models.FloatField(default=0.0, null=True, blank=True)
  transform3 = models.FloatField(default=0.0, null=True, blank=True)
  transform4 = models.FloatField(default=0.0, null=True, blank=True)
  transform5 = models.FloatField(default=0.0, null=True, blank=True)
  transform6 = models.FloatField(default=1.0, null=True, blank=True)
  transform7 = models.FloatField(default=0.0, null=True, blank=True)
  transform8 = models.FloatField(default=0.0, null=True, blank=True)
  transform9 = models.FloatField(default=0.0, null=True, blank=True)
  transform10 = models.FloatField(default=0.0, null=True, blank=True)
  transform11 = models.FloatField(default=1.0, null=True, blank=True)
  transform12 = models.FloatField(default=0.0, null=True, blank=True)
  transform13 = models.FloatField(default=0.0, null=True, blank=True)
  transform14 = models.FloatField(default=0.0, null=True, blank=True)
  transform15 = models.FloatField(default=0.0, null=True, blank=True)
  transform16 = models.FloatField(default=1.0, null=True, blank=True)
  transform_type = models.CharField(max_length=10, choices=CHILD_SCENE_TRANSFORM_CHOICES,
                                    default=MATRIX)
  transform_source = models.CharField(
    max_length=16, choices=CHILD_SCENE_TRANSFORM_SOURCE_CHOICES,
    default=TRANSFORM_SOURCE_MANUAL, blank=True,
    help_text="How the child pose was obtained. Geospatial links are recomputed when "
              "either scene's map corners or scale change. Visual (3D gizmo) and "
              "manual links are never auto-refreshed.")
  host_name = models.CharField("Hostname or IP", max_length=200, null=True, blank=True)
  mqtt_username = models.CharField("MQTT Username", max_length=200, null=True, blank=True)
  mqtt_password = models.CharField("MQTT Password", max_length=200, null=True, blank=True)
  retrack = models.BooleanField("Retrack objects", choices=BOOLEAN_CHOICES, default=True, blank=True)
  cached_rois = models.JSONField("Cached remote rois", default=list, blank=True)
  cached_tripwires = models.JSONField("Cached remote tripwires", default=list, blank=True)
  cached_sensors = models.JSONField("Cached remote sensors", default=list, blank=True)

  @property
  def cameraPose(self):
    return ScenescapeCameraPose(ScenescapeCameraPose.arrayToDictionary(
      [self.transform1, self.transform2, self.transform3, self.transform4,
       self.transform5, self.transform6, self.transform7, self.transform8,
       self.transform9, self.transform10, self.transform11, self.transform12,
       self.transform13, self.transform14, self.transform15, self.transform16],
      self.transform_type), None)

  def save(self, *args, **kwargs):
    super().save(*args, **kwargs)
    transaction.on_commit(sendUpdateCommand)
    return

  def delete(self, *args, **kwargs):
    super().delete(*args, **kwargs)
    transaction.on_commit(sendUpdateCommand)
    return

class PubSubACL(models.Model):
  user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='acls')
  topic = models.CharField(choices=TOPIC_CHOICES, max_length=50)
  access = models.IntegerField(choices=ACCESS_CHOICES, default=0)

  class Meta:
    constraints = [
      models.UniqueConstraint(
        fields=["user", "topic"],
        name="%(app_label)s_%(class)s_unique_user_topic"
      )
    ]

  def __str__(self):
    return f"ACL for {self.user.username} on {self.topic} (Access choice: {self.access})"

class CalibrationMarker(models.Model):
  marker_id = models.CharField(max_length=50, primary_key=True)
  apriltag_id = models.CharField(max_length=10)
  dims = ListField(default=list)
  scene = models.ForeignKey(Scene, on_delete=models.CASCADE)

  def __str__(self):
    return self.marker_id

class Sensor(models.Model):
  sensor_id = models.CharField(max_length=20, default=None, unique=True, verbose_name="Sensor ID")
  name = models.CharField(max_length=200, unique=True)
  sensor_type_choices = (('camera', 'Camera'),
                         ('generic', 'generic'))
  type = models.CharField(max_length=200, choices=sensor_type_choices)
  scene = models.ForeignKey(Scene, null=True, on_delete=models.SET_NULL)
  icon = models.ImageField(default=None, null=True, blank=True)
#  map = models.ImageField(default=None, null=True, blank=False)

  def __str__(self):
    return self.name

  def __init__(self, *args, **kwargs):
    super().__init__(*args, **kwargs)
    self._original_sensor_id = self.sensor_id
    self._original_name = self.name

  def calibrateString(self):
    return "calibrate-" + self.type

  def areaJSON(self):

    rdict = {'area': self.singletonsensor.area,
             'radius': self.singletonsensor.radius,
             'x': self.singletonsensor.map_x,
             'y': self.singletonsensor.map_y,
             'points': []}
    for point in self.singletonsensor.points.all():
      rdict['points'].append([point.x, point.y])

    sectors = self.singletonsensor.get_sectors()
    rdict['sectors'] = {'thresholds':sectors[0], 'range_max':sectors[1]}

    return json.dumps(rdict)

  def save(self, *args, **kwargs):
    super().save(*args, **kwargs)
    transaction.on_commit(sendUpdateCommand)
    return

  def delete(self, *args, **kwargs):
    super().delete(*args, **kwargs)
    transaction.on_commit(sendUpdateCommand)
    return

  def delete(self, *args, **kwargs):
    # Check if an icon file also needs to be deleted
    if self.icon:
      storage, path = self.icon.storage, self.icon.path
      super().delete(*args, **kwargs)
      storage.delete(path)
    else:
      super().delete(*args, **kwargs)
    return

class Pipeline(models.Model):
  """A locally stored GStreamer definition, not an active runtime pipeline."""

  name = models.CharField(max_length=200, unique=True)
  pipeline = models.TextField(verbose_name="Pipeline string")
  vippet_pipeline_id = models.TextField(null=True, blank=True, editable=False)

  class Meta:
    ordering = ['name']

  def __str__(self):
    return self.name


class PendingDLSPSStop(models.Model):
  """DLSPS instance of a deleted camera that could not be confirmed stopped yet."""

  # Null while only the launch attempt is known (the camera was deleted while its start was
  # unconfirmed); the instance is then found by the launch marker in its launch string.
  instance_id = models.UUIDField(unique=True, null=True, blank=True)
  launch_id = models.UUIDField(unique=True, null=True, blank=True)
  attempts = models.PositiveIntegerField(default=0)
  last_error = models.TextField(blank=True, default="")
  created_at = models.DateTimeField(auto_now_add=True)
  next_retry_at = models.DateTimeField(null=True, blank=True)

  def __str__(self):
    return str(self.instance_id or f"launch {self.launch_id}")


class Cam(Sensor):
  DEFAULT_INTRINSICS = {"fx":570.0,"fy":570.0,"cx":320.0,"cy":240.0}
  # Written only by manager.pipeline_runtime (under a row lock); ordinary saves leave them alone.
  RUNTIME_FIELDS = frozenset({'dlsps_instance_id', 'dlsps_pipeline_digest', 'dlsps_launch_id'})

  dlsps_instance_id = models.UUIDField(null=True, blank=True, editable=False)
  # sha256 of the camera-bound pipeline string the recorded DLSPS instance was started with.
  dlsps_pipeline_digest = models.CharField(max_length=64, null=True, blank=True, editable=False)
  # Unique ID of the last start attempt, embedded in the launch string as a marker element, so an
  # instance whose start request got no answer can be found again.
  dlsps_launch_id = models.UUIDField(null=True, blank=True, editable=False)
  pipeline = models.ForeignKey(Pipeline, null=True, blank=True, on_delete=models.SET_NULL,
                               related_name="cameras",
                               help_text="Selecting a pipeline starts it on DL Streamer Pipeline Server for this camera; changing or clearing it stops the running instance.")
  command = models.CharField(default=None, max_length=512, null=True,
                             verbose_name="Camera (Video Source)")
  camerachain = models.CharField(default=None, max_length=64, null=True, verbose_name="Camera Chain")
  threshold = models.FloatField(default=None, null=True, blank=True)
  aspect = models.CharField(default=None, max_length=64, null=True, blank=True)
  # allow for null value for backward compatibility, defaults to 'AUTO' if null
  cv_subsystem = models.CharField(default='AUTO', max_length=64, null=True, blank=False,
                                verbose_name="Decode Device", choices=CV_SUBSYSTEM_CHOICES)
  undistort = models.BooleanField(default=False, null=False, blank=False, verbose_name="Undistort")

  transforms = ListField(blank=True, default=list)
  pose_locked = models.BooleanField(default=False, verbose_name="Pose locked")
  # ADR 18: durable calibration writer identity for runtime pose_provenance.origin.
  calibration_origin = models.CharField(
    max_length=64, default='manager.rest', blank=True,
    verbose_name="Calibration origin")
  transform_type = models.CharField(max_length=26, choices=CAM_TRANSFORM_CHOICES,
                                    default=POINT_CORRESPONDENCE)
  width = models.IntegerField(default=640, null=False, blank=False)
  height = models.IntegerField(default=480, null=False, blank=False)
  scene_x = models.IntegerField(default=None, null=True, blank=True)
  scene_y = models.IntegerField(default=None, null=True, blank=True)
  scene_z = models.IntegerField(default=None, null=True, blank=True)
  intrinsics_fx = models.FloatField(
    default=None, null=True, blank=True, validators=[MinValueValidator(0.001)])
  intrinsics_fy = models.FloatField(
    default=None, null=True, blank=True, validators=[MinValueValidator(0.001)])
  intrinsics_cx = models.FloatField(
    default=None, null=True, blank=True, validators=[MinValueValidator(0.001)])
  intrinsics_cy = models.FloatField(
    default=None, null=True, blank=True, validators=[MinValueValidator(0.001)])
  distortion_k1 = models.FloatField(default=None, null=True, blank=True)
  distortion_k2 = models.FloatField(default=None, null=True, blank=True)
  distortion_p1 = models.FloatField(default=None, null=True, blank=True)
  distortion_p2 = models.FloatField(default=None, null=True, blank=True)
  distortion_k3 = models.FloatField(default=None, null=True, blank=True)
  sensor = models.CharField(max_length=512, null=True, blank=True)
  sensorchain = models.CharField(max_length=64, null=True, blank=True)
  sensorattrib = models.CharField(max_length=64, null=True, blank=True)
  window = models.BooleanField(default=False)
  usetimestamps = models.BooleanField(default=False)
  virtual = models.CharField(max_length=512, null=True, blank=True)
  debug = models.BooleanField(default=False)
  override_saved_intrinstics = models.BooleanField(default=False)
  frames = models.IntegerField(null=True, blank=True, validators=[MinValueValidator(1)])
  stats = models.BooleanField(default=False)
  waitforstable = models.BooleanField(default=False)
  preprocess = models.BooleanField(default=False)
  realtime = models.BooleanField(default=False)
  faketime = models.BooleanField(default=False)
  modelconfig = models.CharField(max_length=512, null=True, blank=True, verbose_name="Model Config", default='model_config.json')
  rootcert = models.CharField(max_length=64, null=True, blank=True)
  cert = models.CharField(max_length=64, null=True, blank=True)
  cvcores = models.IntegerField(null=True, blank=True)
  ovcores = models.IntegerField(null=True, blank=True)
  unwarp = models.BooleanField(default=False)
  ovmshost = models.CharField(max_length=64, null=True, blank=True)
  framerate = models.IntegerField(null=True, blank=True, validators=[MinValueValidator(1)])
  maxcache = models.IntegerField(null=True, blank=True, validators=[MinValueValidator(1)])
  filter = models.CharField(max_length=64, choices=CAM_FILTER_CHOICES, default=NONE)
  disable_rotation = models.BooleanField(default=False)
  maxdistance = models.FloatField(null=True, blank=True, validators=[MinValueValidator(0.001)])
  use_camera_pipeline = models.BooleanField("Use Camera Pipeline", default=False, null=True, blank=True,
                                            help_text="Enable to directly apply the Camera Pipeline string in the camera VA pipeline instead of generating it automatically from camera settings.")
  camera_pipeline = models.TextField(max_length=5000, null=True, blank=True,
                                     help_text="The camera pipeline string in gst-launch-1.0 syntax which will be applied in camera VA pipeline once 'Use Camera Pipeline' is enabled and 'Save Camera' button is clicked. Please review and/or adjust it before applying.")
  ptz_calibration = models.JSONField(default=None, null=True, blank=True)
  detection_labels = models.TextField(max_length=2000, null=True, blank=True,
                                   verbose_name="Detection Labels",
                                   help_text="Detection labels to use, one per line")

  class Meta:
    constraints = [
      models.UniqueConstraint(fields=['pipeline'], name='unique_camera_pipeline'),
    ]

  @property
  def transformation(self):
    return ScenescapeCameraPose.arrayToDictionary(self.transforms, self.transform_type)

  @property
  def poseProvenance(self):
    origin = self.calibration_origin or POSE_ORIGIN_MANAGER_REST
    return {'class': POSE_CLASS_CALIBRATION, 'origin': origin}

  def logData(self, sensor_type, jdata):
    timestamp = get_epoch_time(jdata['timestamp'])
    for obj in jdata['objects']:
      # Logging only for person ?!
      if sensor_type == 'person':
        log = DataLog(timestamp)
        log.pk = None
        log.save()
        slog = CamLog(log=log, sensor=self,
                      pid=int(obj['id']),
                      x=obj['bounding_box']['x'], y=obj['bounding_box']['y'],
                      width=obj['bounding_box']['width'],
                      height=obj['bounding_box']['height'])
        slog.save()
    return

  def cameraData(self, action):
    if self.scene is None:
      scene_name = ""
    else:
      scene_name = self.scene.name
    if self._original_sensor_id is None:
      self._original_sensor_id = ""
    if self._original_name is None:
      self._original_name = ""
    camera_data = {
      'sensor_id': self.sensor_id,
      'name': self.name,
      'scene': scene_name,
      'pose_locked': self.pose_locked,
      'scene_uid': str(self.scene_id) if self.scene_id else None,
      'command': self.command,
      'camerachain': self.camerachain,
      'threshold': self.threshold,
      'aspect': self.aspect,
      'cv_subsystem': self.cv_subsystem,
      'intrinsics_cx': self.intrinsics_cx,
      'intrinsics_cy': self.intrinsics_cy,
      'intrinsics_fx': self.intrinsics_fx,
      'intrinsics_fy': self.intrinsics_fy,
      'distortion_k1': self.distortion_k1,
      'distortion_k2': self.distortion_k2,
      'distortion_p1': self.distortion_p1,
      'distortion_p2': self.distortion_p2,
      'distortion_k3': self.distortion_k3,
      'previous_sensor_id': self._original_sensor_id,
      'previous_name': self._original_name,
      'action': action,
      'width': self.width, # resolution
      'height': self.height, # resolution
      'sensor': self.sensor,
      'sensorchain': self.sensorchain,
      'sensorattrib': self.sensorattrib,
      'window': self.window,
      'usetimestamps': self.usetimestamps,
      'virtual': self.virtual,
      'debug': self.debug,
      'override_saved_intrinstics': self.override_saved_intrinstics,
      'frames': self.frames,
      'stats': self.stats,
      'waitforstable': self.waitforstable,
      'preprocess': self.preprocess,
      'realtime': self.realtime,
      'faketime': self.faketime,
      'modelconfig': self.modelconfig,
      'rootcert': self.rootcert,
      'cert': self.cert,
      'cvcores': self.cvcores,
      'ovcores': self.ovcores,
      'unwarp': self.unwarp,
      'ovmshost': self.ovmshost,
      'framerate': self.framerate,
      'maxcache': self.maxcache,
      'filter': self.filter,
      'disable_rotation': self.disable_rotation,
      'maxdistance': self.maxdistance,
      'use_camera_pipeline': self.use_camera_pipeline,
      'camera_pipeline': self.camera_pipeline,
      'undistort': self.undistort,
      'detection_labels': self.detection_labels,
    }
    return camera_data

  def _defaultPrincipalPoint(self, size, key):
    return float(size) / 2.0 if size else self.DEFAULT_INTRINSICS[key]

  def _reset_pose_if_scene_changed(self, update_fields):
    """Clears the scene-relative pose when an existing camera moves to another scene.

    Returns (scene_changed, original_scene).
    """
    if self.pk is None:
      return False, None
    if update_fields is not None and not {"scene", "scene_id"} & set(update_fields):
      return False, None
    try:
      original = Cam.objects.get(pk=self.pk)
    except Cam.DoesNotExist:
      return False, None
    scene_id = self._meta.get_field("scene").target_field.to_python(self.scene_id)
    if original.scene_id == scene_id:
      return False, None
    # Keep the pose if this save explicitly supplies a new one (e.g. scene
    # import re-linking a camera); otherwise drop the previous scene's pose.
    if not getattr(self, "_pose_supplied", False):
      self.transforms = []
    self.scene_x = None
    self.scene_y = None
    self.scene_z = None
    return True, original.scene

  def _applyDefaultIntrinsics(self):
    """Prefer a principal point centered on the registered sensor frame."""
    # Create with resolution 1280x720 (and no explicit cx/cy) stores 640,360
    # instead of the 640x480-era defaults 320,240.
    if self.intrinsics_cx is None:
      self.intrinsics_cx = self._defaultPrincipalPoint(self.width, 'cx')
    if self.intrinsics_cy is None:
      self.intrinsics_cy = self._defaultPrincipalPoint(self.height, 'cy')
    if self.intrinsics_fx is None:
      self.intrinsics_fx = self.DEFAULT_INTRINSICS['fx']
    if self.intrinsics_fy is None:
      self.intrinsics_fy = self.DEFAULT_INTRINSICS['fy']
    if self.cv_subsystem is None:
      self.cv_subsystem = 'AUTO'

  @property
  def dlsps_start_uncertain(self):
    """True when the last start request got no usable answer, so its instance is unknown."""
    return self.dlsps_instance_id is None and self.dlsps_launch_id is not None

  def _fields_without_runtime_state(self):
    """Loaded concrete fields except the DLSPS runtime state.

    A camera loaded before a concurrent pipeline start must not overwrite the instance that start
    recorded, so full saves of existing rows skip the runtime fields.
    """
    deferred = self.get_deferred_fields()
    return [f.name for f in self._meta.concrete_fields
            if not f.primary_key and f.name not in self.RUNTIME_FIELDS
            and f.attname not in deferred]

  def save(self, *args, **kwargs):
    # Normalize positional save() args so update_fields is only read and modified via kwargs
    for name, value in zip(("force_insert", "force_update", "using", "update_fields"), args):
      kwargs.setdefault(name, value)
    args = ()

    # Reset camera pose when reassigned to a different scene
    update_fields = kwargs.get("update_fields")
    scene_changed, original_scene = self._reset_pose_if_scene_changed(update_fields)
    self._applyDefaultIntrinsics()

    if scene_changed and update_fields is not None:
      kwargs["update_fields"] = set(update_fields) | {
        "transforms", "scene_x", "scene_y", "scene_z"
      }
    if settings.ENABLE_MLOPS_FLOW and kwargs.get("update_fields") is None and not self._state.adding \
        and not kwargs.get("force_insert"):
      kwargs["update_fields"] = self._fields_without_runtime_state()

    super().save(*args, **kwargs)

    # Invalidate cached scene so camera pose/calibration changes are reflected
    invalidate_scene_cache(self.scene, original_scene if scene_changed else None)

    # Clear cache again after transaction commits to prevent concurrent requests from
    # repopulating with pre-commit DB state (handles ATOMIC_REQUESTS race condition)
    calibration = self.ptz_calibration or {}
    camera_config_update = {
      'camera_id': self.sensor_id,
      'calibration_version': calibration.get('calibration_version'),
    }
    transaction.on_commit(lambda: sendUpdateCommand(
      camera_data=self.cameraData('save'), camera_config_update=camera_config_update))
    transaction.on_commit(lambda: invalidate_scene_cache(self.scene, original_scene if scene_changed else None))
    return

  def delete(self, *args, **kwargs):
    # Invalidate cached scene so camera deletion is reflected
    scene = self.scene
    super().delete(*args, **kwargs)
    invalidate_scene_cache(scene)

    # Clear cache again after transaction commits to prevent concurrent requests from
    # repopulating with pre-commit DB state (handles ATOMIC_REQUESTS race condition)
    transaction.on_commit(lambda: sendUpdateCommand(camera_data=self.cameraData('delete')))
    transaction.on_commit(lambda: invalidate_scene_cache(scene))
    return


@receiver(pre_delete, sender=Cam)
def stop_deleted_camera_pipeline(sender, instance, **kwargs):
  """Queue the stop of a deleted camera's DLSPS instance in the deletion transaction.

  ``pre_delete`` also runs for queryset deletes and for deletes cascading from ``Sensor``.
  """
  if not settings.ENABLE_MLOPS_FLOW:
    return
  # Deferred import: pipeline_runtime imports this module.
  from manager.pipeline_runtime import record_deleted_camera_instance
  record_deleted_camera_instance(instance.pk)


class SingletonSensor(Sensor):
  map_x = models.FloatField(default=None, null=True, blank=True)
  map_y = models.FloatField(default=None, null=True, blank=True)
  area = models.CharField(max_length=16, choices=AREA_CHOICES, default='scene')
  radius = models.FloatField(default=None, null=True, blank=True)
  visible = models.BooleanField(default=False)
  singleton_type = models.CharField("Type of Sensor", max_length=20, choices=SINGLETON_CHOICES,
                                    default='environmental')

  def notifydbupdate(self):
    transaction.on_commit(sendUpdateCommand)
    return

  def get_sectors(self):
    if not hasattr(self, 'singleton_scalar_threshold'):
      return [{"color": "green", "color_min": "0"}, {"color": "yellow", "color_min": "2"}, {"color": "red", "color_min": "5"}], 10
    return self.singleton_scalar_threshold.sectors, self.singleton_scalar_threshold.range_max

  def delete(self, *args, **kwargs):
    super().delete(*args, **kwargs)
    transaction.on_commit(sendUpdateCommand)
    return

class DataLog(models.Model):
  timestamp = models.FloatField(db_index=True)

class MobileObject(models.Model):
  timestamp = models.FloatField(db_index=True)
  scene = models.ForeignKey(Scene, null=True, on_delete=models.SET_NULL)
  previous = models.OneToOneField('self', on_delete=models.CASCADE,
                                  null=True, blank=True, default=None)
  pid = models.IntegerField(default=None)
  x = models.FloatField(default=None, null=True, blank=True)
  y = models.FloatField(default=None, null=True, blank=True)

  def velocity(self):
    if not self.previous:
      return None
    xd = self.x - self.previous.x
    yd = self.y - self.previous.y
    td = self.log.timestamp - self.previous.log.timestamp
    if td == 0.0:
      return (0, 0)
    return (xd / td, yd / td)

  def expected(self, ts):
    v = self.velocity()
    if not v:
      v = (0, 0)
    return (self.x + v[0] * (ts - self.log.timestamp),
            self.y + v[1] * (ts - self.log.timestamp))

class Vehicle(MobileObject):
  pass

class CamLog(models.Model):
  log = models.OneToOneField(DataLog, on_delete=models.CASCADE,
                             primary_key=True, related_name="camLog")
  sensor = models.ForeignKey(Sensor, on_delete=models.CASCADE, db_index=True)
  pid = models.IntegerField(default=None, null=True, blank=True)
  x = models.FloatField(default=None, null=True, blank=True)
  y = models.FloatField(default=None, null=True, blank=True)
  width = models.FloatField(default=None, null=True, blank=True)
  height = models.FloatField(default=None, null=True, blank=True)

class SceneLog(models.Model):
  log = models.OneToOneField(DataLog, on_delete=models.CASCADE, primary_key=True)
  scene = models.ForeignKey(Scene, on_delete=models.CASCADE)

class BoundingBox(models.Model):
  name = models.CharField(max_length=200)

  def boundingBox(self):
    tx = None
    ty = None
    bx = None
    by = None
    for point in self.points.all():
      if not tx or point.x < tx:
        tx = point.x
      if not ty or point.y < ty:
        ty = point.y
      if not bx or point.x > bx:
        bx = point.x
      if not by or point.y > by:
        by = point.y
    if not tx:
      return None
    return ((tx, ty), (bx, by))

  def notifydbupdate(self):
    transaction.on_commit(sendUpdateCommand)
    return

  def delete(self, *args, **kwargs):
    super().delete(*args, **kwargs)
    self.notifydbupdate()
    return

class BoundingBoxPoints(models.Model):
  sequence = models.IntegerField(default=None, null=True, blank=True)
  x = models.FloatField(default=None, null=True, blank=True)
  y = models.FloatField(default=None, null=True, blank=True)

class Region(BoundingBox):
  uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
  scene = models.ForeignKey(Scene, on_delete=models.CASCADE, related_name="regions")
  buffer_size = models.FloatField(default=0.0, null=False, blank=False, validators=[MinValueValidator(0)])
  # Currently, there is no ROI support for objects under the ground plane.
  height = models.FloatField(default=1.0, null=False, blank=False, validators=[MinValueValidator(0.001)])
  volumetric = models.BooleanField(choices=BOOLEAN_CHOICES, default=False, null=True)
  visible = models.BooleanField(default=False)
  roi_type = models.CharField(max_length=150, default='', blank=True, help_text='Type or category of the Region of Interest')

  def get_sectors(self):
    if not hasattr(self, 'roi_occupancy_threshold'):
      return [{"color": "green", "color_min": "0"}, {"color": "yellow", "color_min": "2"}, {"color": "red", "color_min": "5"}], 10
    return self.roi_occupancy_threshold.sectors, self.roi_occupancy_threshold.range_max

class RegionPoint(BoundingBoxPoints):
  region = models.ForeignKey(Region, on_delete=models.CASCADE, related_name="points")

class Tripwire(BoundingBox):
  uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
  scene = models.ForeignKey(Scene, on_delete=models.CASCADE, related_name="tripwires")
  height = models.FloatField(default=1.0, null=False, blank=False)
  visible = models.BooleanField(default=False)
  tripwire_type = models.CharField(max_length=150, default='', blank=True, help_text='Type or category of the tripwire')

class TripwirePoint(BoundingBoxPoints):
  tripwire = models.ForeignKey(Tripwire, on_delete=models.CASCADE, related_name="points")

class SingletonAreaPoint(BoundingBoxPoints):
  singleton = models.ForeignKey(
    SingletonSensor, on_delete=models.CASCADE, related_name="points")

class Event(models.Model):
  region = models.ForeignKey(Region, on_delete=models.CASCADE, related_name="events")
  timestamp = models.FloatField(db_index=True)

# Default functions for Asset3D array fields
def default_geometric_center():
  return [0.0, 0.0, 0.0]

def default_center_of_mass():
  return [0.0, 0.0, 0.0]

def default_friction_coefficients():
  return [0.5, 0.4]

MARK_GEOMETRY_CHOICES = [
  ("box", "Box"),
  ("capsule", "Capsule"),
  ("cylinder", "Cylinder"),
]

class Asset3D(models.Model):
  name = models.CharField("Class Name", max_length=200, unique=True)
  x_size = models.FloatField("Object size in x-axis", default=1.0, validators=[MinValueValidator(0.0)])
  y_size = models.FloatField("Object size in y-axis", default=1.0, validators=[MinValueValidator(0.0)])
  z_size = models.FloatField("Object size in z-axis", default=1.0, validators=[MinValueValidator(0.0)])
  x_buffer_size = models.FloatField("Object buffer size in x-axis", default=0.0)
  y_buffer_size = models.FloatField("Object buffer size in y-axis", default=0.0)
  z_buffer_size = models.FloatField("Object buffer size in z-axis", default=0.0)
  mark_color = models.CharField("Mark Color", max_length=20, default="#888888", blank=True)
  # Primitive drawn for live marks / the mark editor when no GLB is configured.
  mark_geometry = models.CharField(
    "Mark geometry",
    max_length=16,
    choices=MARK_GEOMETRY_CHOICES,
    default="box",
    help_text="Box, capsule, or cylinder used when no GLB is set",
  )
  model_3d = models.FileField(blank=True, null=True,
                              validators=[FileExtensionValidator(["glb"]), validate_glb])
  rotation_x = models.FloatField("X Rotation (degrees)", default=0.0, null=True, blank=True)
  rotation_y = models.FloatField("Y Rotation (degrees)", default=0.0, null=True, blank=True)
  rotation_z = models.FloatField("Z Rotation (degrees)", default=0.0, null=True, blank=True)
  translation_x = models.FloatField("X Translation (meters)", default=0.0,
                                    null=True, blank=True)
  translation_y = models.FloatField("Y Translation (meters)", default=0.0,
                                    null=True, blank=True)
  translation_z = models.FloatField("Z Translation (meters)", default=0.0,
                                    null=True, blank=True)
  # Legacy uniform scale; kept in sync with scale_x for older consumers.
  scale = models.FloatField("Scale", default=1.0, null=True, blank=True)
  scale_x = models.FloatField("X Scale", default=1.0, null=True, blank=True)
  scale_y = models.FloatField("Y Scale", default=1.0, null=True, blank=True)
  scale_z = models.FloatField("Z Scale", default=1.0, null=True, blank=True)
  rotation_from_velocity = models.BooleanField(choices=BOOLEAN_CHOICES, default=False, null=True)
  tracking_radius = models.FloatField("Tracking radius (meters)", default=2.0)
  shift_type = models.IntegerField(choices=SHIFT_TYPE, default=1, null=True)
  project_to_map = models.BooleanField(choices=BOOLEAN_CHOICES, default=False, null=True)

  # Physics properties
  geometric_center = ListField(
    default=default_geometric_center,
    null=True,
    blank=True,
    help_text="Geometric center offset [x, y, z] in meters from bottom center"
  )
  mass = models.FloatField("Mass (kg)", default=1.0, null=True, blank=True,
                          validators=[MinValueValidator(0.0)])
  center_of_mass = ListField(
    default=default_center_of_mass,
    null=True,
    blank=True,
    help_text="Center of mass offset [x, y, z] in meters from geometric center"
  )
  is_static = models.BooleanField("Is Static", choices=BOOLEAN_CHOICES, default=False, null=True, blank=True,
                                 help_text="Whether object can move on its own")
  ttl = models.FloatField("Time to Live (seconds)", default=0.0, null=True, blank=True,
                         validators=[MinValueValidator(0.0)],
                         help_text="Time to live for track expiration (0 = infinite)")
  linear_damping = models.FloatField("Linear Damping", default=0.05, null=True, blank=True,
                                    validators=[MinValueValidator(0.0), MaxValueValidator(1.0)],
                                    help_text="Resistance to linear motion (0.0 - 1.0)")
  angular_damping = models.FloatField("Angular Damping", default=0.05, null=True, blank=True,
                                     validators=[MinValueValidator(0.0), MaxValueValidator(1.0)],
                                     help_text="Resistance to angular motion (0.0 - 1.0)")
  coefficient_of_restitution = models.FloatField("Coefficient of Restitution", default=0.5, null=True, blank=True,
                                                validators=[MinValueValidator(0.0), MaxValueValidator(1.0)],
                                                help_text="Bounciness for collisions (0.0 - 1.0)")
  friction_coefficients = ListField(
    default=default_friction_coefficients,
    null=True,
    blank=True,
    help_text="Friction coefficients [static, dynamic]"
  )

  def __str__(self):
    return self.name

  def delete(self, *args, **kwargs):
    # Check if a 3D model also needs to be deleted
    if self.model_3d:
      storage, path = self.model_3d.storage, self.model_3d.path
      # Delete the model before the file
      super().delete(*args, **kwargs)
      # Delete the file after the model
      storage.delete(path)
    else:
      super().delete(*args, **kwargs)
    transaction.on_commit(sendUpdateCommand)
    return

  def save(self, *args, **kwargs):
    # Prefer per-axis scale; fill gaps from legacy uniform `scale` (or 1.0).
    uniform = self.scale if self.scale is not None else 1.0
    if self.scale_x is None:
      self.scale_x = uniform
    if self.scale_y is None:
      self.scale_y = uniform
    if self.scale_z is None:
      self.scale_z = uniform
    # Keep scalar `scale` aligned with X for older readers.
    self.scale = self.scale_x
    super().save(*args, **kwargs)
    transaction.on_commit(sendUpdateCommand)
    return

class DatabaseStatus(models.Model):
  is_ready = models.BooleanField(default=False)

  @classmethod
  def get_instance(cls):
    obj, _ = cls.objects.get_or_create(pk=1)
    return obj

  def save(self, *args, **kwargs):
    # Ensure that there is only one instance of this model
    self.pk = 1
    super(DatabaseStatus, self).save(*args, **kwargs)

class RegionOccupancyThreshold(models.Model):
  region = models.OneToOneField(Region, on_delete=models.CASCADE, related_name='roi_occupancy_threshold')
  sectors = models.JSONField(default=list)
  range_max = models.IntegerField(default=10)

  def save(self, *args, **kwargs):
    super().save(*args, **kwargs)
    return

  def __str__(self):
    return f"Occupancy Thresholds for {self.region}"

class SingletonScalarThreshold(models.Model):
  singleton = models.OneToOneField(SingletonSensor, on_delete=models.CASCADE, related_name='singleton_scalar_threshold')
  sectors = models.JSONField(default=list)
  range_max = models.IntegerField(default=10)

  def save(self, *args, **kwargs):
    super().save(*args, **kwargs)
    return
