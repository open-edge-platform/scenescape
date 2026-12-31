# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import io
import os
import tempfile

from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from PIL import Image

from manager.models import Scene
from manager.serializers import SceneSerializer
from manager.validators import ALLOWED_VIDEO_EXTENSIONS, VIDEO_MAP_ERROR, validate_map_file


def _videoUpload(ext=".mp4"):
  return SimpleUploadedFile(f"clip{ext}", b"not-really-a-video", content_type="video/mp4")


def _pngUpload():
  buffer = io.BytesIO()
  Image.new("RGB", (4, 4)).save(buffer, format="PNG")
  return SimpleUploadedFile("map.png", buffer.getvalue(), content_type="image/png")


def _postSceneCreate(client, **extra):
  data = {
    'name': 'video_map_scene',
    'map_type': 'map_upload',
    'scale': '1.0',
    'output_lla': 'False',
  }
  data.update(extra)
  return client.post(reverse('scene_create'), data=data)


class ValidateMapFileVideoTestCase(TestCase):
  def test_rejects_every_video_extension(self):
    for ext in ALLOWED_VIDEO_EXTENSIONS | {".MP4"}:
      with self.subTest(ext=ext):
        with self.assertRaisesMessage(ValidationError, VIDEO_MAP_ERROR):
          validate_map_file(_videoUpload(ext))

  def test_accepts_image_map(self):
    validate_map_file(_pngUpload())


class SceneCreateVideoMapTestCase(TestCase):
  def setUp(self):
    user = User.objects.create_superuser('test_user', 'test_user@intel.com', 'testpassword')
    self.client.force_login(user)

  def test_create_with_video_map_is_rejected(self):
    response = _postSceneCreate(self.client, map=_videoUpload())

    self.assertEqual(response.status_code, 200)
    self.assertContains(response, "Video files cannot be used as a scene map")
    self.assertFalse(Scene.objects.filter(name='video_map_scene').exists())

  def test_serializer_rejects_video_map(self):
    serializer = SceneSerializer(data={'name': 'video_map_scene', 'map': _videoUpload()})

    self.assertFalse(serializer.is_valid())
    self.assertIn('map', serializer.errors)


class SceneCreateGeneratedMapTestCase(TestCase):
  GENERATED = 'geospatial_map_20261207_120000_' + 'a' * 32 + '.png'
  CORNERS = '[[45.0, 7.0, 0], [45.1, 7.0, 0], [45.1, 7.1, 0], [45.0, 7.1, 0]]'

  def setUp(self):
    user = User.objects.create_superuser('test_user', 'test_user@intel.com', 'testpassword')
    self.client.force_login(user)
    media = tempfile.TemporaryDirectory()
    self.addCleanup(media.cleanup)
    media_settings = self.settings(MEDIA_ROOT=media.name)
    media_settings.enable()
    self.addCleanup(media_settings.disable)
    Image.new("RGB", (4, 4)).save(os.path.join(media.name, self.GENERATED))

  def test_generated_map_replaces_stale_video_upload(self):
    response = _postSceneCreate(self.client, map_type='geospatial_map', map=_videoUpload(),
                                generated_map_filename=self.GENERATED)

    self.assertEqual(response.status_code, 302)
    self.assertEqual(Scene.objects.get(name='video_map_scene').map.name, self.GENERATED)

  def test_unknown_generated_map_is_rejected(self):
    for filename in ('../manager/settings.py', 'geospatial_map_20261207_120001.png'):
      with self.subTest(filename=filename):
        response = _postSceneCreate(self.client, map_type='geospatial_map',
                                    generated_map_filename=filename)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Generated map not found")
        self.assertFalse(Scene.objects.filter(name='video_map_scene').exists())

  def test_uploaded_file_with_generated_name_is_revalidated(self):
    # An ordinary upload can keep a name that matches the generated pattern in the same directory
    name = 'geospatial_map_20261207_120002_' + 'b' * 32 + '.png'
    Image.new("RGB", (9, 1)).save(os.path.join(settings.MEDIA_ROOT, name))
    with self.settings(GEOSPATIAL_SNAPSHOT_MAX_DIMENSION=8):
      response = _postSceneCreate(self.client, map_type='geospatial_map', generated_map_filename=name)

    self.assertEqual(response.status_code, 200)
    self.assertContains(response, "Generated map not found")
    self.assertFalse(Scene.objects.filter(name='video_map_scene').exists())

  def test_generated_map_is_decoded_once_per_request(self):
    from unittest.mock import patch
    from manager import views
    with patch.object(views, '_is_valid_png', wraps=views._is_valid_png) as check:
      response = _postSceneCreate(self.client, map_type='geospatial_map',
                                  generated_map_filename=self.GENERATED)

    self.assertEqual(response.status_code, 302)
    self.assertEqual(check.call_count, 1)

  def test_update_generated_map_replaces_stale_video_upload(self):
    scene = Scene.objects.create(name='video_map_scene')
    response = self._postSceneUpdate(scene, map_type='geospatial_map', map=_videoUpload(),
                                     generated_map_filename=self.GENERATED)

    self.assertEqual(response.status_code, 302)
    scene.refresh_from_db()
    self.assertEqual(scene.map.name, self.GENERATED)

  def test_update_generated_map_with_output_lla_on_scene_without_map(self):
    scene = Scene.objects.create(name='video_map_scene')
    response = self._postSceneUpdate(scene, map_type='geospatial_map', output_lla='True',
                                     map_corners_lla=self.CORNERS,
                                     generated_map_filename=self.GENERATED)

    self.assertEqual(response.status_code, 302)
    scene.refresh_from_db()
    self.assertEqual(scene.map.name, self.GENERATED)
    self.assertTrue(scene.output_lla)

  def test_update_unknown_generated_map_with_output_lla_is_rejected(self):
    scene = Scene.objects.create(name='video_map_scene')
    response = self._postSceneUpdate(scene, map_type='geospatial_map', output_lla='True',
                                     map_corners_lla=self.CORNERS,
                                     generated_map_filename='geospatial_map_20261207_120001.png')

    self.assertEqual(response.status_code, 200)
    self.assertContains(response, "Generated map not found")
    scene.refresh_from_db()
    self.assertFalse(scene.map)

  def test_stale_generated_map_ignored_for_map_upload(self):
    response = _postSceneCreate(self.client, map=_pngUpload(),
                                generated_map_filename=self.GENERATED)
    self.assertEqual(response.status_code, 302)
    self.assertEqual(Scene.objects.get(name='video_map_scene').map.name, 'map.png')

    scene = Scene.objects.create(name='update_scene')
    response = self._postSceneUpdate(scene, map_type='map_upload', map=_pngUpload(),
                                     generated_map_filename=self.GENERATED)
    self.assertEqual(response.status_code, 302)
    scene.refresh_from_db()
    self.assertNotEqual(scene.map.name, self.GENERATED)
    self.assertTrue(scene.map.name.startswith('map'))

  def _postSceneUpdate(self, scene, **extra):
    data = {
      'name': scene.name,
      'rotation_x': '0', 'rotation_y': '0', 'rotation_z': '0',
      'translation_x': '0', 'translation_y': '0', 'translation_z': '0',
      'scale_x': '1', 'scale_y': '1', 'scale_z': '1',
      'output_lla': 'False',
      'camera_calibration': 'Markerless',
    }
    data.update(extra)
    return self.client.post(reverse('scene_update', args=[scene.pk]), data=data)


class ClearVideoMapsMigrationTestCase(TransactionTestCase):
  def test_clears_only_video_maps(self):
    old_target = [('manager', '0013_dlsps_pipeline_integration')]
    new_target = [('manager', '0014_scene_map_formats')]
    executor = MigrationExecutor(connection)
    executor.migrate(old_target)
    try:
      old_scene = executor.loader.project_state(old_target).apps.get_model('manager', 'Scene')
      video_scene = old_scene.objects.create(name='video_scene', map='clip.MP4')
      image_scene = old_scene.objects.create(name='image_scene', map='map.png')

      executor = MigrationExecutor(connection)
      executor.migrate(new_target)

      new_scene = executor.loader.project_state(new_target).apps.get_model('manager', 'Scene')
      self.assertFalse(new_scene.objects.get(pk=video_scene.pk).map)
      self.assertEqual(new_scene.objects.get(pk=image_scene.pk).map.name, 'map.png')
    finally:
      executor = MigrationExecutor(connection)
      executor.migrate(executor.loader.graph.leaf_nodes())
