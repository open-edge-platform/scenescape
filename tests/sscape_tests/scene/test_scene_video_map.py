# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import io

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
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

  def _post(self, upload):
    return self.client.post(reverse('scene_create'), data={
      'name': 'video_map_scene',
      'map_type': 'map_upload',
      'map': upload,
      'scale': '1.0',
      'output_lla': 'False',
    })

  def test_create_with_video_map_is_rejected(self):
    response = self._post(_videoUpload())

    self.assertEqual(response.status_code, 200)
    self.assertContains(response, "Video files cannot be used as a scene map")
    self.assertFalse(Scene.objects.filter(name='video_map_scene').exists())

  def test_serializer_rejects_video_map(self):
    serializer = SceneSerializer(data={'name': 'video_map_scene', 'map': _videoUpload()})

    self.assertFalse(serializer.is_valid())
    self.assertIn('map', serializer.errors)
