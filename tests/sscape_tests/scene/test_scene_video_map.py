# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import io
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from PIL import Image
from rest_framework.test import APIRequestFactory, force_authenticate

from manager.api import ManageThing
from manager.models import Scene
from manager.serializers import SceneSerializer
from manager.validators import ALLOWED_VIDEO_EXTENSIONS, VIDEO_MAP_ERROR, validate_map_file


def _videoUpload(ext=".mp4"):
  return SimpleUploadedFile(f"clip{ext}", b"not-really-a-video", content_type="video/mp4")


def _pngUpload():
  buffer = io.BytesIO()
  Image.new("RGB", (4, 4)).save(buffer, format="PNG")
  return SimpleUploadedFile("map.png", buffer.getvalue(), content_type="image/png")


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
    self.admin = User.objects.create_superuser('test_user', 'test_user@intel.com', 'testpassword')

  def test_create_with_video_map_is_rejected(self):
    request = APIRequestFactory().post(
      '/api/v1/scene',
      {'name': 'video_map_scene', 'scale': 100, 'map': _videoUpload()},
      format='multipart')
    force_authenticate(request, user=self.admin)
    with patch('manager.models.sendUpdateCommand'):
      response = ManageThing.as_view()(request, thing_type='scene')

    self.assertEqual(response.status_code, 400)
    self.assertIn(VIDEO_MAP_ERROR, str(response.data['map']))
    self.assertFalse(Scene.objects.filter(name='video_map_scene').exists())

  def test_serializer_rejects_video_map(self):
    serializer = SceneSerializer(data={'name': 'video_map_scene', 'map': _videoUpload()})

    self.assertFalse(serializer.is_valid())
    self.assertIn('map', serializer.errors)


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
