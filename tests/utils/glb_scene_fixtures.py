# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Shared GLB test fixtures: geospatial scenes with a frame, snapshot maps and stored GLB layers."""

import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
from django.core.files.base import ContentFile
from django.test import override_settings
from PIL import Image

from manager.models import GlbLayer, Scene
from tests.utils.geo_footprint import localFootprintCornersLLA

TEST_GLB_FILE = (
  Path(__file__).resolve().parent.parent / "sscape_tests" / "mesh_util" / "test_data" / "scene.glb"
)
CENTER_ANCHOR = {
  'lat': 37.38,
  'lng': -121.96,
  'heading_deg': 0.0,
  'footprint_m': {'width': 10.0, 'height': 10.0},
}


def create_geo_scene(name, center_lat=37.38, center_lng=-121.96):
  """Geospatial scene with output_lla and a 100 m frame around its centre."""
  scene = Scene.objects.create(
    name=name,
    map_type="geospatial_map",
    map_center_lat=center_lat,
    map_center_lng=center_lng,
    output_lla=True
  )
  scene.map_corners_lla = localFootprintCornersLLA(
    center_lat=center_lat, center_lng=center_lng, heading_deg=0.0,
    width_m=100.0, height_m=100.0
  ).tolist()
  scene.save()
  return scene


def set_snapshot_map(scene, media_root):
  """Give the scene a PNG snapshot map, as a geospatial scene has before a GLB is applied."""
  Image.fromarray(np.zeros((16, 16, 3), dtype=np.uint8)).save(
    os.path.join(media_root, 'snap.png'), format='PNG')
  scene.map = 'snap.png'
  with patch.object(Scene, 'saveThumbnail'), patch('manager.models.sendUpdateCommand'):
    scene.save()
  return Scene.objects.get(pk=scene.pk)


def store_layer(scene, anchor, enabled=False, name='stored.glb', glb_bytes=None):
  """Store the test GLB, or glb_bytes, as a layer of the scene under MEDIA_ROOT."""
  if glb_bytes is None:
    glb_bytes = TEST_GLB_FILE.read_bytes()
  layer = GlbLayer(scene=scene, anchor=anchor, enabled=enabled, order=scene.glb_layers.count())
  layer.file.save(name, ContentFile(glb_bytes), save=False)
  layer.save()
  return layer


class GlbSceneMixin:
  """TestCase helpers: a temp MEDIA_ROOT for the test and a snapshot map on self.scene."""

  def _use_media_root(self):
    """Point MEDIA_ROOT at a temp dir that is removed after the test."""
    self.temp_dir = tempfile.TemporaryDirectory()
    self.addCleanup(self.temp_dir.cleanup)
    patcher = override_settings(MEDIA_ROOT=self.temp_dir.name)
    patcher.enable()
    self.addCleanup(patcher.disable)

  def _set_snapshot_map(self):
    """Give self.scene a PNG snapshot map; see set_snapshot_map."""
    self.scene = set_snapshot_map(self.scene, self.temp_dir.name)
