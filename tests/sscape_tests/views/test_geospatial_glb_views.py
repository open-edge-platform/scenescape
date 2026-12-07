#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests for GeospatialGlbPreview and GeospatialGlb endpoints: staging, preview, commit."""

import json
import os
import re
import tempfile
import time
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.contrib.auth.models import User

import numpy as np

from manager import glb_staging, glb_state
from manager.forms import SceneUpdateForm
from manager.models import GlbLayer, Scene, Region, RegionPoint, SingletonSensor, glb_preview_name
from tests.utils.geo_footprint import localFootprintCornersLLA
from scene_common.glb_top_view import getMeshSize
from scene_common.mesh_util import extractMeshFromGLB


TEST_GLB_FILE = Path(__file__).resolve().parent.parent / "mesh_util" / "test_data" / "scene.glb"
MAP_REQUIRED_MSG = "If 'Output geospatial coordinates' is enabled then map corners LLA and map file are required."


class TestGeospatialGlbPreview(TestCase):
  """Verifies the geospatial-glb-preview endpoint: auth, validation, staging, preview."""

  def setUp(self):
    """Create superuser, scene, mock rendering."""
    self.user = User.objects.create_superuser("test_user", "test@intel.com", "pass")
    self.client.force_login(self.user)
    self.scene = Scene.objects.create(
      name="test_scene", map_type="geospatial_map",
      map_center_lat=37.38689, map_center_lng=-121.96411,
    )
    self.temp_dir = tempfile.TemporaryDirectory()
    self.staging_dir = os.path.join(self.temp_dir.name, "glb_staging")
    os.makedirs(self.staging_dir, exist_ok=True)
    override = override_settings(MEDIA_ROOT=self.temp_dir.name)
    override.enable()
    self.addCleanup(override.disable)
    self.addCleanup(self.temp_dir.cleanup)
    render_patch = patch.object(
      glb_staging, "generateOrthoView",
      return_value=(np.zeros((8, 8, 3), dtype=np.uint8), 5.0, [0.0, 0.0])
    )
    self.render_mock = render_patch.start()
    self.addCleanup(render_patch.stop)

  def _upload_glb(self, scene_uid, file_data=None, filename="test.glb"):
    if file_data is None:
      file_data = TEST_GLB_FILE.read_bytes()
    upload = SimpleUploadedFile(filename, file_data)
    return self.client.post(
      reverse("geospatial_glb_preview", kwargs={"scene_uid": scene_uid}),
      {"file": upload}, follow=False,
    )

  def test_superuser_upload_returns_200_with_token_and_metadata(self):
    """Superuser upload returns 200 with token, preview_url, footprint, anchor, px_per_m."""
    response = self._upload_glb(self.scene.id)
    self.assertEqual(response.status_code, 200)
    result = json.loads(response.content)
    for key in ("token", "preview_url", "footprint_m", "anchor", "px_per_m"):
      self.assertIn(key, result)
    self.assertIn(f"{result['token']}.png", result["preview_url"])
    self.assertGreater(result["footprint_m"]["width"], 0)
    self.assertGreater(result["footprint_m"]["height"], 0)
    self.assertAlmostEqual(result["anchor"]["lat"], self.scene.map_center_lat, places=5)
    self.assertAlmostEqual(result["anchor"]["lng"], self.scene.map_center_lng, places=5)
    self.assertEqual(result["anchor"]["heading_deg"], 0.0)
    self.assertGreater(result["px_per_m"], 0)
    for ext in ("glb", "png"):
      self.assertTrue(os.path.exists(os.path.join(self.staging_dir, f"{result['token']}.{ext}")))
    rendered_scene = self.render_mock.call_args[0][0]
    self.assertEqual(rendered_scene.rotation_x, glb_staging.ALIGN_ROTATION_X)

  def test_uploaded_filename_is_server_token_not_client_name(self):
    """Uploaded file with malicious name saved as <uuid>.glb only."""
    response = self._upload_glb(self.scene.id, filename="../evil.glb")
    self.assertEqual(response.status_code, 200)
    result = json.loads(response.content)
    token = result["token"]
    glb_files = [f for f in os.listdir(self.staging_dir) if f.endswith(".glb")]
    self.assertEqual(len(glb_files), 1)
    self.assertEqual(glb_files[0], f"{token}.glb")

  def test_unauthenticated_or_non_superuser_upload_is_rejected_with_403(self):
    """Anonymous and logged-in non-superuser requests both receive 403 Forbidden."""
    self.client.logout()
    self.assertEqual(self._upload_glb(self.scene.id).status_code, 403)
    self.client.force_login(User.objects.create_user("regular", "regular@intel.com", "pass"))
    self.assertEqual(self._upload_glb(self.scene.id).status_code, 403)

  def test_unusable_scene_or_upload_returns_its_status(self):
    """Unknown scene, wrong map type, missing centre and a non-.glb name are each refused."""
    non_geo = Scene.objects.create(name="non_geo", map_type="other")
    no_center = Scene.objects.create(name="no_center", map_type="geospatial_map")
    cases = [
      ("unknown scene", "00000000-0000-0000-0000-000000000000", "test.glb", 404, None),
      ("non-geospatial map type", non_geo.id, "test.glb", 400, "geospatial_map"),
      ("no map centre", no_center.id, "test.glb", 400, "centre"),
      ("non-.glb name", self.scene.id, "test.obj", 400, None),
    ]
    for label, scene_uid, filename, status, text in cases:
      with self.subTest(label):
        resp = self._upload_glb(scene_uid, filename=filename)
        self.assertEqual(resp.status_code, status)
        if text:
          self.assertIn(text, json.loads(resp.content)["error"].lower())

  def test_missing_file_field_returns_400(self):
    """Request without 'file' field returns 400 Bad Request."""
    response = self.client.post(
      reverse("geospatial_glb_preview", kwargs={"scene_uid": self.scene.id}),
      {}, follow=False,
    )
    self.assertEqual(response.status_code, 400)

  def test_garbage_bytes_returns_400_with_validation_message_and_no_staged_files(self):
    """Invalid GLB data returns 400 with the scene upload form's message and leaves no staged files."""
    response = self._upload_glb(self.scene.id, file_data=b"garbage")
    self.assertEqual(response.status_code, 400)
    self.assertIn("(.glb)", json.loads(response.content)["error"])
    self.assertEqual(len(os.listdir(self.staging_dir)), 0)

  def test_oversized_file_returns_413_with_configured_limit(self):
    """GLB over MAX_GLB_BYTES returns 413; the message names the configured limit, not a hardcoded one."""
    with patch.object(glb_staging, "MAX_GLB_BYTES", 3 * 1024 * 1024 // 2):
      response = self._upload_glb(self.scene.id, file_data=b"x" * (2 * 1024 * 1024))
    self.assertEqual(response.status_code, 413)
    self.assertIn("1.5 MB", json.loads(response.content)["error"])

  def test_update_page_passes_configured_limits_to_template(self):
    """The scene update page carries the upload, layer, and anchor limits the server enforces."""
    with patch.object(glb_staging, "MAX_GLB_BYTES", 5 * 1024 * 1024):
      response = self.client.get(reverse("scene_update", kwargs={"pk": self.scene.id}))
    self.assertContains(response, 'data-max-upload-bytes="5242880"')
    self.assertContains(response, f'data-max-layers="{settings.GLB_MAX_LAYERS}"')
    self.assertContains(response, f'data-max-anchor-km="{glb_state.MAX_ANCHOR_DISTANCE_KM}"')

  def test_stale_files_are_purged_before_new_upload(self):
    """Stale files (>24h old) are removed; fresh files kept."""
    stale = [os.path.join(self.staging_dir, name) for name in ("stale.glb", "stale.png")]
    fresh_glb = os.path.join(self.staging_dir, "fresh.glb")
    stale_time = time.time() - (25 * 3600)
    for path in stale:
      Path(path).write_bytes(b"stale")
      os.utime(path, (stale_time, stale_time))
    Path(fresh_glb).write_bytes(b"fresh")
    response = self._upload_glb(self.scene.id)
    self.assertEqual(response.status_code, 200)
    for path in stale:
      self.assertFalse(os.path.exists(path))
    self.assertTrue(os.path.exists(fresh_glb))

  def test_render_error_returns_500_and_cleans_up_staged_files(self):
    """Build_preview error returns 500 and removes staged files."""
    self.render_mock.side_effect = RuntimeError("Render failed")
    response = self._upload_glb(self.scene.id)
    self.assertEqual(response.status_code, 500)
    self.assertIn("error", json.loads(response.content))
    self.assertEqual(len(os.listdir(self.staging_dir)), 0)

  def test_write_failure_removes_partial_file_and_reraises(self):
    """OSError mid-write re-raises and leaves no partial GLB in staging."""
    upload = Mock(size=7)

    def failing_chunks():
      yield b"partial"
      raise OSError("disk full")

    upload.chunks.side_effect = failing_chunks
    with patch.object(glb_staging, "validate_glb"):
      with self.assertRaises(OSError):
        glb_staging.stage_glb(upload)
    self.assertEqual(os.listdir(self.staging_dir), [])


class CommitBaseSetup(TestCase):
  """Base for GeospatialGlbCommit tests; patches generateOrthoView and sendUpdateCommand."""

  def setUp(self):
    """Superuser, geospatial scene, temp media, real file ops, mocked render+mqtt."""
    self.user = User.objects.create_superuser("admin", "admin@intel.com", "pass")
    self.scene = Scene.objects.create(
      name="geo_scene", map_type="geospatial_map",
      map_center_lat=37.38689, map_center_lng=-121.96411, output_lla=True
    )
    self.temp_dir = tempfile.TemporaryDirectory()
    self.addCleanup(self.temp_dir.cleanup)
    self.media_root = self.temp_dir.name
    self.staging_dir = os.path.join(self.media_root, glb_staging.STAGING_SUBDIR)
    os.makedirs(self.staging_dir, exist_ok=True)
    override = override_settings(MEDIA_ROOT=self.media_root)
    override.enable()
    self.addCleanup(override.disable)

    # Patch generateOrthoView to avoid renderer segfault; Scene.save() calls saveThumbnail()
    from manager import models as models_module
    render_patch = patch.object(
      models_module, "generateOrthoView",
      return_value=(np.zeros((8, 8, 3), dtype=np.uint8), 5.0, [0.0, 0.0])
    )
    self.render_mock = render_patch.start()
    self.addCleanup(render_patch.stop)

    # Patch sendUpdateCommand (MQTT); captured via captureOnCommitCallbacks
    mqtt_patch = patch.object(models_module, "sendUpdateCommand")
    self.mqtt_mock = mqtt_patch.start()
    self.addCleanup(mqtt_patch.stop)

    self.client.force_login(self.user)

  def _stage_glb(self):
    """Copy test.glb to staging; return token."""
    token = str(uuid.uuid4())
    Path(self.staging_dir, f'{token}.glb').write_bytes(TEST_GLB_FILE.read_bytes())
    return token

  def _create_old_map(self):
    """Create a small real PNG and set scene.map to it; return filename."""
    png = np.zeros((8, 8, 3), dtype=np.uint8)
    from PIL import Image
    img = Image.fromarray(png)
    fn = "old_map.png"
    path = os.path.join(self.media_root, fn)
    img.save(path, format='PNG')
    Scene.objects.filter(pk=self.scene.pk).update(map=fn)
    self.scene.refresh_from_db()
    return fn

  def _set_frame(self):
    """Give the scene a 100 m frame so GLB apply can compute its pose."""
    frame = localFootprintCornersLLA(
      center_lat=37.38689, center_lng=-121.96411, heading_deg=0.0,
      width_m=100.0, height_m=100.0,
    ).tolist()
    Scene.objects.filter(pk=self.scene.pk).update(map_corners_lla=frame)
    self.scene.refresh_from_db()

  def _layer(self):
    """The single stored GLB layer of the scene."""
    return self.scene.glb_layers.get()

  def _apply_glb(self, enabled=True):
    return self.client.put(
      reverse('geospatial_glb_layer', kwargs={'scene_uid': self.scene.id, 'layer_id': self._layer().id}),
      data=json.dumps({'enabled': enabled}), content_type='application/json'
    )

  def _post_commit(self, scene_uid=None, **body):
    return self.client.post(
      reverse('geospatial_glbs', kwargs={'scene_uid': scene_uid or self.scene.id}),
      data=json.dumps(body), content_type='application/json'
    )

  def _post_commit_with_failing_footprint(self, token):
    """POST a commit whose footprint computation raises."""
    with patch.object(glb_state, '_get_aligned_footprint_size_m', side_effect=RuntimeError('Alignment failed')):
      return self._post_commit(token=token, anchor={'lat': 37.39, 'lng': -121.97, 'heading_deg': 0})

  def _apply_stored_glb(self):
    """Store a GLB at a fixed anchor over a flat map, then apply it."""
    self._create_old_map()
    self._set_frame()
    token = self._stage_glb()
    with self.captureOnCommitCallbacks(execute=True):
      self._post_commit(token=token, anchor={'lat': 37.39, 'lng': -121.97, 'heading_deg': 45.0})
    with self.captureOnCommitCallbacks(execute=True):
      self._apply_glb()
    self.scene.refresh_from_db()
    self.assertTrue(self.scene.use_glb_map)


class TestGeospatialGlbCommit(CommitBaseSetup):
  """Tests for POST/GET geospatial-glb endpoint: commit and read-back."""

  def test_commit_stores_glb_then_put_applies_it(self):
    """POST stores the GLB and leaves the map alone; PUT use_glb_map applies it."""
    old_map_fn = self._create_old_map()
    self._set_frame()
    token = self._stage_glb()
    body = {'token': token, 'anchor': {'lat': 37.39, 'lng': -121.97, 'heading_deg': 45.0}}

    with self.captureOnCommitCallbacks(execute=True):
      resp = self._post_commit(**body)

    self.assertEqual(resp.status_code, 200)
    result = json.loads(resp.content)
    self.assertIn('anchor', result)
    self.assertIn('footprint_m', result)
    self.assertIn('preview_url', result)

    self.scene.refresh_from_db()
    self.assertTrue(self._layer().file.name.endswith('.glb'))
    self.assertFalse(self.scene.use_glb_map)
    self.assertTrue(self.scene.map.name.endswith('.png'))
    self.assertTrue(os.path.exists(os.path.join(self.media_root, old_map_fn)))
    self.assertFalse(os.path.exists(os.path.join(self.staging_dir, f'{token}.glb')))

    # Footprint follows the X/Y extents after the ALIGN_ROTATION_X axis conversion
    mesh, _ = extractMeshFromGLB(self._layer().file.path, rotation=[glb_staging.ALIGN_ROTATION_X, 0.0, 0.0])
    extent_w, extent_h, _ = getMeshSize(mesh)
    self.assertAlmostEqual(result['footprint_m']['width'], extent_w, places=2)
    self.assertAlmostEqual(result['footprint_m']['height'], extent_h, places=2)

    with self.captureOnCommitCallbacks(execute=True):
      resp = self._apply_glb()
    self.assertEqual(resp.status_code, 200)

    self.scene.refresh_from_db()
    self.assertTrue(self.scene.use_glb_map)
    self.assertTrue(self.scene.map.name.endswith('.glb'))
    self.assertTrue(os.path.exists(self.scene.map.path))
    self.assertEqual(len(self.scene.map_corners_lla), 4)
    self.assertTrue(self.scene.base_map.name.endswith('.png'))
    self.mqtt_mock.assert_called_with(scene_id=self.scene.id)

  def test_unapply_restores_the_flat_map_it_replaced(self):
    """Unapply after applying over a flat map brings the flat map back instead of leaving no map."""
    self._apply_stored_glb()
    resp = self._apply_glb(enabled=False)

    self.assertEqual(resp.status_code, 200)
    self.scene.refresh_from_db()
    self.assertFalse(self.scene.use_glb_map)
    self.assertTrue(self.scene.map)
    self.assertTrue(self.scene.map.name.endswith('.png'))

  def test_commit_stores_thumbnail_when_save_skips_regeneration(self):
    """Thumbnail is stored on apply even when Scene.save() skips regenerating it."""
    self._create_old_map()
    self._set_frame()
    token = self._stage_glb()
    body = {'token': token, 'anchor': {'lat': 37.39, 'lng': -121.97, 'heading_deg': 45.0}}

    with self.captureOnCommitCallbacks(execute=True):
      self._post_commit(**body)
    with patch.object(Scene, "regenerateThumbnail", return_value=False):
      with self.captureOnCommitCallbacks(execute=True):
        resp = self._apply_glb()

    self.assertEqual(resp.status_code, 200)
    self.scene.refresh_from_db()
    self.assertTrue(self.scene.thumbnail)

  def test_commit_anchor_round_trips_with_tolerance(self):
    """GET after commit returns anchor matching posted within 1e-6 deg / 0.01 deg heading."""
    token = self._stage_glb()
    posted_lat, posted_lng, posted_hdg = 37.38689, -121.96411, 370.0
    anchor = {'lat': posted_lat, 'lng': posted_lng, 'heading_deg': posted_hdg}

    with self.captureOnCommitCallbacks(execute=True):
      resp = self._post_commit(token=token, anchor=anchor, acknowledge_frame_change=False)
    self.assertEqual(resp.status_code, 200)

    resp2 = self.client.get(
      reverse('geospatial_glbs', kwargs={'scene_uid': self.scene.id})
    )
    self.assertEqual(resp2.status_code, 200)
    result = json.loads(resp2.content)['layers'][0]

    self.assertAlmostEqual(result['anchor']['lat'], posted_lat, places=6)
    self.assertAlmostEqual(result['anchor']['lng'], posted_lng, places=6)
    # heading normalized: 370 % 360 = 10
    self.assertAlmostEqual(result['anchor']['heading_deg'], 10.0, places=2)

  def test_get_on_png_map_reports_no_layers(self):
    """GET on a scene with only a PNG map returns 200 with no layers and the layer limit."""
    self._create_old_map()
    resp = self.client.get(
      reverse('geospatial_glbs', kwargs={'scene_uid': self.scene.id})
    )
    self.assertEqual(resp.status_code, 200)
    self.assertEqual(json.loads(resp.content), {'max_layers': 100, 'layers': []})

  def test_commit_with_sensor_and_region_stores_without_map_change(self):
    """POST succeeds with existing sensors/regions and does not change the applied map."""
    old_map_fn = self._create_old_map()
    region = Region.objects.create(scene=self.scene, name='test', roi_type='test')
    RegionPoint.objects.create(region=region, x=0, y=0, sequence=0)
    RegionPoint.objects.create(region=region, x=1, y=0, sequence=1)
    RegionPoint.objects.create(region=region, x=1, y=1, sequence=2)
    SingletonSensor.objects.create(scene=self.scene, name='s1', sensor_id='s1')
    token = self._stage_glb()
    body = {'token': token, 'anchor': {'lat': 37.39, 'lng': -121.97, 'heading_deg': 0}}

    with self.captureOnCommitCallbacks(execute=True):
      resp = self._post_commit(**body)
    self.assertEqual(resp.status_code, 200)
    self.scene.refresh_from_db()
    self.assertTrue(self.scene.map.name.endswith('.png'))
    self.assertEqual(self.scene.map.name, old_map_fn)
    self.assertTrue(self._layer().file.name.endswith('.glb'))

  @override_settings(GLB_MAX_LAYERS=2)
  def test_two_layers_are_listed_and_a_third_upload_is_refused(self):
    """Positive: two uploads are both listed; a third is refused with 409 and stores no row."""
    self._create_old_map()
    anchor = {'lat': 37.39, 'lng': -121.97, 'heading_deg': 0}
    for _ in range(2):
      with self.captureOnCommitCallbacks(execute=True):
        resp = self._post_commit(token=self._stage_glb(), anchor=anchor)
      self.assertEqual(resp.status_code, 200)

    listing = json.loads(self.client.get(
      reverse('geospatial_glbs', kwargs={'scene_uid': self.scene.id})).content)
    self.assertEqual((listing['max_layers'], len(listing['layers'])), (2, 2))

    resp = self._post_commit(token=self._stage_glb(), anchor=anchor)
    self.assertEqual(resp.status_code, 409)
    self.assertEqual(self.scene.glb_layers.count(), 2)

  def test_layer_of_another_scene_is_not_found(self):
    """Negative: a layer id from a different scene returns 404 and is not changed."""
    other = Scene.objects.create(
      name='other_geo', map_type='geospatial_map',
      map_center_lat=37.38689, map_center_lng=-121.96411, output_lla=True)
    foreign = GlbLayer.objects.create(scene=other, order=0, enabled=False, file='glb_maps/other.glb')
    resp = self.client.put(
      reverse('geospatial_glb_layer', kwargs={'scene_uid': self.scene.id, 'layer_id': foreign.id}),
      data=json.dumps({'enabled': True}), content_type='application/json')
    self.assertEqual(resp.status_code, 404)
    foreign.refresh_from_db()
    self.assertFalse(foreign.enabled)

  def test_unknown_or_non_geospatial_scene_is_rejected(self):
    """GET and POST return 404 for an unknown scene and 400 for a non-geospatial one."""
    non_geo = Scene.objects.create(name='non_geo', map_type='other')
    unknown = '00000000-0000-0000-0000-000000000000'
    anchor = {'lat': 37.39, 'lng': -121.97, 'heading_deg': 0}
    for scene_uid, status in ((unknown, 404), (non_geo.id, 400)):
      with self.subTest(scene_uid=scene_uid, method='GET'):
        resp = self.client.get(reverse('geospatial_glbs', kwargs={'scene_uid': scene_uid}))
        self.assertEqual(resp.status_code, status)
      with self.subTest(scene_uid=scene_uid, method='POST'):
        resp = self._post_commit(scene_uid, token=self._stage_glb(), anchor=anchor)
        self.assertEqual(resp.status_code, status)

  def test_commit_with_non_uuid_layer_id_is_not_found(self):
    """A layer_id that is not a UUID returns 404 'No such GLB layer', not a server error."""
    anchor = {'lat': 37.39, 'lng': -121.97, 'heading_deg': 0}
    resp = self._post_commit(token=self._stage_glb(), anchor=anchor, layer_id='not-a-uuid')
    self.assertEqual(resp.status_code, 404)
    self.assertEqual(resp.json(), {'error': 'No such GLB layer'})

  def test_reads_need_a_login_and_writes_need_a_superuser(self):
    """A logged-in non-superuser may GET but not POST; anonymous GET and POST are refused and nothing is stored."""
    url = reverse('geospatial_glbs', kwargs={'scene_uid': self.scene.id})
    token = self._stage_glb()
    anchor = {'lat': 37.39, 'lng': -121.97, 'heading_deg': 0}
    self.client.force_login(User.objects.create_user('regular', 'reg@intel.com', 'pass'))
    self.assertEqual(self.client.get(url).status_code, 200)
    self.assertEqual(self._post_commit(token=token, anchor=anchor).status_code, 403)
    self.client.logout()
    self.assertEqual(self.client.get(url).status_code, 403)
    self.assertEqual(self._post_commit(token=token, anchor=anchor).status_code, 403)
    self.scene.refresh_from_db()
    self.assertFalse(self.scene.glb_layers.exists())

  def test_invalid_commit_bodies_are_rejected(self):
    """Bad tokens, bad anchors, missing anchors and non-object bodies return 400; an unknown token returns 404."""
    token = self._stage_glb()
    anchor = {'lat': 37.39, 'lng': -121.97, 'heading_deg': 0}
    bad_anchors = [
      [], 'point', None, 123,
      {**anchor, 'lat': 91}, {**anchor, 'lat': -91}, {**anchor, 'lng': 181},
      {'lat': '37', 'lng': '-121', 'heading_deg': '0'},
    ]
    for bad_token in ['../../etc/passwd', '/etc/passwd', 'not-a-uuid', 123, None, [], {}]:
      with self.subTest(token=bad_token):
        self.assertEqual(self._post_commit(token=bad_token, anchor=anchor).status_code, 400)
    for bad_anchor in bad_anchors:
      with self.subTest(anchor=bad_anchor):
        self.assertEqual(self._post_commit(token=token, anchor=bad_anchor).status_code, 400)
    self.assertEqual(self._post_commit(token=token).status_code, 400, 'missing anchor')
    self.assertEqual(self._post_commit(token=str(uuid.uuid4()), anchor=anchor).status_code, 404)
    # NaN is not valid JSON and a JSON list is not an object; the DRF parser rejects both
    url = reverse('geospatial_glbs', kwargs={'scene_uid': self.scene.id})
    nan_body = f'{{"token": "{token}", "anchor": {{"lat": NaN, "lng": -121, "heading_deg": 0}}}}'
    for body in (nan_body, json.dumps([])):
      with self.subTest(body=body[:24]):
        resp = self.client.post(url, data=body, content_type='application/json')
        self.assertEqual(resp.status_code, 400)

  def test_atomicity_failure_leaves_no_new_file_original_intact(self):
    """POST where mesh footprint fails: 500, new map removed, old map kept."""
    old_map_fn = self._create_old_map()
    token = self._stage_glb()

    resp = self._post_commit_with_failing_footprint(token)

    self.assertEqual(resp.status_code, 500)

    self.scene.refresh_from_db()
    self.assertTrue(self.scene.map.name.endswith('.png'))
    self.assertIsNone(self.scene.map_corners_lla)

    # Only old map and glb_staging dir in MEDIA_ROOT
    media_files = os.listdir(self.media_root)
    self.assertIn('glb_staging', media_files)
    self.assertIn(old_map_fn, media_files)
    self.assertTrue(os.path.exists(os.path.join(self.staging_dir, f'{token}.glb')))

    self.mqtt_mock.assert_not_called()

  def test_atomicity_failure_no_previous_map_leaves_no_leaked_file(self):
    """POST on scene with no map fails: 500; MEDIA_ROOT has only glb_staging, no leaked .glb."""
    token = self._stage_glb()

    resp = self._post_commit_with_failing_footprint(token)

    self.assertEqual(resp.status_code, 500)

    # Only the staged GLB may remain as a .glb; the failed commit must not leak one
    stored = [os.path.join(d, f) for d, _, files in os.walk(self.media_root) for f in files if f.endswith('.glb')]
    self.assertEqual(stored, [os.path.join(self.staging_dir, f'{token}.glb')])

  def test_commit_success_no_previous_map(self):
    """POST on scene with no previous map -> 200; GLB stored, map stays empty, staged file removed."""
    token = self._stage_glb()
    body = {'token': token, 'anchor': {'lat': 37.39, 'lng': -121.97, 'heading_deg': 0}}

    with self.captureOnCommitCallbacks(execute=True):
      resp = self._post_commit(**body)

    self.assertEqual(resp.status_code, 200)
    self.scene.refresh_from_db()
    self.assertTrue(self._layer().file.name.endswith('.glb'))
    self.assertFalse(self.scene.map)
    self.assertFalse(self.scene.use_glb_map)
    self.assertFalse(os.path.exists(os.path.join(self.staging_dir, f'{token}.glb')))
    self.mqtt_mock.assert_called_with(scene_id=self.scene.id)


class TestSceneUpdateGlbAnchor(CommitBaseSetup):
  """Save Scene Updates persists a shifted stored-GLB anchor posted in glb_changes."""

  SHIFTED = {'lat': 37.391, 'lng': -121.969, 'heading_deg': 90.0}

  def setUp(self):
    super().setUp()
    self._create_old_map()
    self._set_frame()

  def _commit_glb(self):
    """Store a GLB at the default anchor; the map is left unchanged."""
    token = self._stage_glb()
    body = {'token': token, 'anchor': {'lat': 37.39, 'lng': -121.97, 'heading_deg': 45.0}}
    with self.captureOnCommitCallbacks(execute=True):
      resp = self._post_commit(**body)
    self.assertEqual(resp.status_code, 200)
    self.scene.refresh_from_db()

  def _anchor(self):
    """Anchor of the stored layer."""
    return self._layer().anchor

  def _move_changes(self, anchor):
    """glb_changes payload that moves the stored layer to anchor."""
    return json.dumps([{'layer_id': str(self._layer().id), 'anchor': anchor}])

  def _scene_form_data(self, **overrides):
    """Scene update form data from the stored scene, then overrides; the state token is the stored one."""
    self.scene.refresh_from_db()
    data = {
      'name': self.scene.name,
      'glb_state_token': glb_state.scene_state_token(self.scene),
      'map_type': 'geospatial_map',
      'output_lla': 'True',
      'map_corners_lla': json.dumps(self.scene.map_corners_lla),
      'map_center_lat': self.scene.map_center_lat,
      'map_center_lng': self.scene.map_center_lng,
      'camera_calibration': self.scene.camera_calibration,
      'rotation_x': self.scene.rotation_x, 'rotation_y': self.scene.rotation_y, 'rotation_z': self.scene.rotation_z,
      'translation_x': self.scene.translation_x, 'translation_y': self.scene.translation_y,
      'translation_z': self.scene.translation_z,
      'scale_x': 1.0, 'scale_y': 1.0, 'scale_z': 1.0,
      'use_tracker': 'True',
    }
    data.update(overrides)
    return data

  def _post_scene_form(self, **overrides):
    """POST the scene update form with the stored scene values, then overrides."""
    return self.client.post(reverse('scene_update', args=[self.scene.id]), data=self._scene_form_data(**overrides))

  def test_form_persists_shifted_anchor_with_other_fields(self):
    """The shifted anchor is saved with the form's own fields, keeping the stored footprint."""
    self._commit_glb()
    footprint = self._anchor()['footprint_m']

    resp = self._post_scene_form(name='geo_renamed', glb_changes=self._move_changes(self.SHIFTED))

    self.assertEqual(resp.status_code, 302)
    self.scene.refresh_from_db()
    self.assertEqual(self.scene.name, 'geo_renamed')
    self.assertAlmostEqual(self._anchor()['lat'], 37.391, places=6)
    self.assertAlmostEqual(self._anchor()['lng'], -121.969, places=6)
    self.assertAlmostEqual(self._anchor()['heading_deg'], 90.0, places=6)
    self.assertEqual(self._anchor()['footprint_m'], footprint)

  def test_form_without_glb_changes_leaves_glb_untouched(self):
    """A plain Save Scene Updates does not move the stored GLB."""
    self._commit_glb()
    before = self._anchor()

    resp = self._post_scene_form(name='geo_renamed')

    self.assertEqual(resp.status_code, 302)
    self.scene.refresh_from_db()
    self.assertEqual(self._anchor(), before)

  def test_shift_applied_glb_recomputes_pose_over_posted_corners(self):
    """An applied GLB's corners follow the new anchor, not the stale corners the form posted."""
    self._commit_glb()
    with self.captureOnCommitCallbacks(execute=True):
      self._apply_glb()
    self.scene.refresh_from_db()
    stale_corners = self.scene.map_corners_lla

    resp = self._post_scene_form(
      glb_changes=self._move_changes(self.SHIFTED), map_corners_lla=json.dumps(stale_corners)
    )

    self.assertEqual(resp.status_code, 302)
    self.scene.refresh_from_db()
    self.assertTrue(self.scene.use_glb_map)
    self.assertAlmostEqual(self._anchor()['lat'], 37.391, places=6)
    self.assertNotEqual(self.scene.map_corners_lla, stale_corners)

  def test_stale_form_after_glb_apply_is_rejected_and_state_unchanged(self):
    """Second request posts a form loaded before the first request applied the GLB: 409, state unchanged."""
    self._commit_glb()
    stale_form = self._scene_form_data(name='geo_renamed', glb_changes=self._move_changes(self.SHIFTED))

    # Request 1: apply the stored GLB
    with self.captureOnCommitCallbacks(execute=True):
      self.assertEqual(self._apply_glb().status_code, 200)
    self.scene.refresh_from_db()
    self.assertTrue(self.scene.use_glb_map)
    applied = (
      self.scene.name, self.scene.use_glb_map, self.scene.map.name, self.scene.base_map.name,
      self.scene.rotation_x, self.scene.translation_x, self.scene.map_corners_lla, self._anchor(),
    )

    # Request 2: the stale form still carries the state token of the pre-apply scene
    resp = self.client.post(reverse('scene_update', args=[self.scene.id]), data=stale_form)

    self.assertEqual(resp.status_code, 409)
    self.scene.refresh_from_db()
    self.assertEqual(
      (self.scene.name, self.scene.use_glb_map, self.scene.map.name, self.scene.base_map.name,
       self.scene.rotation_x, self.scene.translation_x, self.scene.map_corners_lla, self._anchor()),
      applied,
    )
    # The 409 page shows the stored values and a current token, so saving it again succeeds
    self.assertTrue(resp.context['stale_form_notice'])
    self.assertEqual(resp.context['glb_state_token'], glb_state.scene_state_token(self.scene))
    self.assertEqual(resp.context['form'].initial['rotation_z'], self.scene.rotation_z)
    retry = self._scene_form_data(name='geo_renamed', glb_state_token=resp.context['glb_state_token'])
    self.assertEqual(self.client.post(reverse('scene_update', args=[self.scene.id]), data=retry).status_code, 302)

  def test_form_edit_of_pose_and_corners_is_saved(self):
    """An intended edit of the pose and corners is not taken for a stale form."""
    Path(self.media_root, 'edit_map.glb').write_bytes(TEST_GLB_FILE.read_bytes())
    Scene.objects.filter(pk=self.scene.pk).update(map='edit_map.glb')
    new_corners = localFootprintCornersLLA(
      center_lat=37.39, center_lng=-121.97, heading_deg=0.0, width_m=80.0, height_m=80.0,
    ).tolist()

    resp = self._post_scene_form(rotation_z=15.0, translation_x=2.5, map_corners_lla=json.dumps(new_corners))

    self.assertEqual(resp.status_code, 302)
    self.scene.refresh_from_db()
    self.assertEqual(self.scene.rotation_z, 15.0)
    self.assertEqual(self.scene.translation_x, 2.5)
    self.assertEqual(self.scene.map_corners_lla, new_corners)

  def test_form_without_state_token_is_not_checked(self):
    """A post without a token (not rendered by the edit page) is saved as before."""
    self._commit_glb()
    stale_form = self._scene_form_data(name='geo_renamed', glb_state_token='')
    with self.captureOnCommitCallbacks(execute=True):
      self.assertEqual(self._apply_glb().status_code, 200)

    resp = self.client.post(reverse('scene_update', args=[self.scene.id]), data=stale_form)

    self.assertEqual(resp.status_code, 302)

  def test_edit_page_carries_the_current_state_token_and_renders_nothing(self):
    """The form carries the stored scene's token; loading the page never renders, even with a missing preview."""
    self._commit_glb()
    preview = glb_preview_name(self._layer().file.path)
    if os.path.exists(preview):
      os.remove(preview)
    self.render_mock.reset_mock()
    with patch.object(glb_staging, 'generateOrthoView') as render:
      resp = self.client.get(reverse('scene_update', args=[self.scene.id]))

    self.assertEqual(resp.status_code, 200)
    self.assertContains(resp, 'name="glb_state_token"')
    self.assertEqual(resp.context['glb_state_token'], glb_state.scene_state_token(self.scene))
    render.assert_not_called()
    self.render_mock.assert_not_called()
    self.assertFalse(os.path.exists(preview))

  def test_failure_between_glb_commit_and_form_save_rolls_back_everything(self):
    """A failure after the GLB commit and before the form save leaves the row, files and staged GLB as before."""
    self._commit_glb()
    self.mqtt_mock.reset_mock()
    layer = self._layer()
    before_row = (self.scene.name, layer.file.name, layer.anchor)
    token = self._stage_glb()
    glb_files_before = self._glb_files()
    glb_changes = json.dumps([{'layer_id': str(layer.id), 'token': token, 'anchor': self.SHIFTED}])
    form_data = self._scene_form_data(name='geo_renamed', glb_changes=glb_changes)

    with patch.object(SceneUpdateForm, 'save', side_effect=RuntimeError('injected failure')):
      with self.assertRaises(RuntimeError):
        self.client.post(reverse('scene_update', args=[self.scene.id]), data=form_data)

    self.scene.refresh_from_db()
    self.assertEqual((self.scene.name, self._layer().file.name, self._layer().anchor), before_row)
    # The replacement GLB written by the commit is removed; the staged file is kept for a retry
    self.assertEqual(self._glb_files(), glb_files_before)
    self.assertTrue(os.path.exists(os.path.join(self.staging_dir, f'{token}.glb')))
    self.mqtt_mock.assert_not_called()

  def _glb_files(self):
    """Sorted paths of every .glb under MEDIA_ROOT, including the staging folder."""
    return sorted(
      os.path.join(d, f) for d, _, files in os.walk(self.media_root) for f in files if f.endswith('.glb')
    )

  def test_rejected_form_posts_show_their_error_and_save_nothing(self):
    """Each rejected glb_changes re-renders the form with its error; the name and stored anchor stay."""
    self._commit_glb()
    layer_id = str(self._layer().id)
    before = self._anchor()
    cases = [
      ('malformed JSON', '{not json', 'Invalid GLB changes'),
      ('latitude out of range', self._move_changes(dict(self.SHIFTED, lat=91.0)), 'Invalid anchor'),
      ('string enabled flag', json.dumps([{'layer_id': layer_id, 'enabled': 'yes'}]), 'enabled must be a boolean'),
      ('layer id not a UUID', json.dumps([{'layer_id': 'not-a-uuid', 'anchor': self.SHIFTED}]), 'No such GLB layer'),
      ('unknown layer', json.dumps([{'layer_id': str(uuid.uuid4()), 'anchor': self.SHIFTED}]), 'No such GLB layer'),
    ]
    for label, changes, message in cases:
      with self.subTest(label):
        resp = self._post_scene_form(name='geo_renamed', glb_changes=changes)
        self.assertEqual(resp.status_code, 200)
        self.assertIn(message, resp.context['form'].non_field_errors())
        self.scene.refresh_from_db()
        self.assertEqual(self.scene.name, 'geo_scene')
        self.assertEqual(self._anchor(), before)
        self.assertFalse(self._layer().enabled)

  def test_staged_glb_is_accepted_with_scene_update(self):
    """Save Scene Updates with a staged GLB stores it in the same save as the other scene fields."""
    token = self._stage_glb()
    changes = json.dumps([{'token': token, 'anchor': self.SHIFTED}])

    with self.captureOnCommitCallbacks(execute=True):
      resp = self._post_scene_form(name='geo_renamed', glb_changes=changes)

    self.assertEqual(resp.status_code, 302)
    self.scene.refresh_from_db()
    self.assertEqual(self.scene.name, 'geo_renamed')
    self.assertTrue(self._layer().file.name.endswith('.glb'))
    self.assertFalse(self.scene.use_glb_map)
    self.assertAlmostEqual(self._anchor()['lat'], 37.391, places=6)
    self.assertAlmostEqual(self._anchor()['lng'], -121.969, places=6)
    self.assertAlmostEqual(self._anchor()['heading_deg'], 90.0, places=6)
    self.assertIn('footprint_m', self._anchor())
    self.assertFalse(os.path.exists(os.path.join(self.staging_dir, f'{token}.glb')))

  def test_new_staged_layer_posted_enabled_is_applied_on_save(self):
    """A new layer posted as enabled is applied to the flat base map in the same save."""
    changes = json.dumps([{'token': self._stage_glb(), 'anchor': self.SHIFTED, 'enabled': True}])

    with self.captureOnCommitCallbacks(execute=True):
      resp = self._post_scene_form(name='geo_renamed', glb_changes=changes)

    self.assertEqual(resp.status_code, 302)
    self.scene.refresh_from_db()
    self.assertTrue(self._layer().enabled)
    self.assertTrue(self.scene.use_glb_map)

  @override_settings(GLB_MAX_LAYERS=3)
  def test_form_saves_two_enabled_layers_together(self):
    """Two enabled layers moved in one form save bake onto the flat base map and the save succeeds."""
    self._commit_glb()
    self._commit_glb()
    layers = list(self.scene.glb_layers.order_by('order'))
    for layer in layers:
      with self.captureOnCommitCallbacks(execute=True):
        resp = self.client.put(
          reverse('geospatial_glb_layer', kwargs={'scene_uid': self.scene.id, 'layer_id': str(layer.id)}),
          data=json.dumps({'enabled': True}), content_type='application/json'
        )
      self.assertEqual(resp.status_code, 200)
    changes = json.dumps([{'layer_id': str(layer.id), 'anchor': self.SHIFTED} for layer in layers])

    with self.captureOnCommitCallbacks(execute=True):
      resp = self._post_scene_form(name='geo_renamed', glb_changes=changes)

    self.assertEqual(resp.status_code, 302)
    self.scene.refresh_from_db()
    self.assertTrue(self.scene.use_glb_map)
    self.assertEqual([layer.enabled for layer in self.scene.glb_layers.order_by('order')], [True, True])

  @override_settings(GLB_MAX_LAYERS=2)
  def test_form_refuses_a_third_staged_layer_over_the_limit(self):
    """Negative: a third staged layer in the form is refused with 409 and no row is added."""
    self._commit_glb()
    self._commit_glb()
    changes = json.dumps([{'token': self._stage_glb(), 'anchor': self.SHIFTED, 'enabled': True}])

    resp = self._post_scene_form(name='geo_renamed', glb_changes=changes)

    self.assertEqual(resp.status_code, 409)
    self.assertEqual(self.scene.glb_layers.count(), 2)

  def test_rejected_staged_glb_is_not_stored_and_its_file_is_kept(self):
    """A staged GLB the form refuses is not stored, and its staged file stays for a retry."""
    cases = [
      ('unknown token', str(uuid.uuid4()), self.SHIFTED, {}, 'Staged GLB not found or expired'),
      ('malformed anchor', None, 'not-an-anchor', {}, 'Invalid anchor'),
      ('map type switched', None, self.SHIFTED, {'map_type': 'map_upload'}, 'Scene map type must be geospatial_map'),
    ]
    for label, token, anchor, overrides, message in cases:
      with self.subTest(label):
        staged = self._stage_glb()
        changes = json.dumps([{'token': token or staged, 'anchor': anchor}])
        resp = self._post_scene_form(name='geo_renamed', glb_changes=changes, **overrides)
        self.assertEqual(resp.status_code, 200)
        self.assertIn(message, resp.context['form'].non_field_errors())
        self.scene.refresh_from_db()
        self.assertEqual(self.scene.name, 'geo_scene')
        self.assertFalse(self.scene.glb_layers.exists())
        self.assertTrue(os.path.exists(os.path.join(self.staging_dir, f'{staged}.glb')))

  def test_clearing_map_on_geospatial_scene_is_rejected(self):
    """Ticking Clear on the map of an output_lla scene is refused, not saved as an empty map."""
    resp = self._post_scene_form(**{'map-clear': 'on'})

    self.assertEqual(resp.status_code, 200)
    self.assertIn(MAP_REQUIRED_MSG, resp.context['form'].non_field_errors())
    self.scene.refresh_from_db()
    self.assertEqual(self.scene.map.name, 'old_map.png')

  def test_clearing_map_with_applied_glb_is_rejected_and_keeps_frame(self):
    """Clearing the map while a GLB is applied is refused, so the original frame survives."""
    self._commit_glb()
    with self.captureOnCommitCallbacks(execute=True):
      self._apply_glb()
    self.scene.refresh_from_db()
    frame = self.scene.base_map_corners_lla

    resp = self._post_scene_form(**{'map-clear': 'on'})

    self.assertEqual(resp.status_code, 200)
    self.assertIn(MAP_REQUIRED_MSG, resp.context['form'].non_field_errors())
    self.scene.refresh_from_db()
    self.assertTrue(self.scene.use_glb_map)
    self.assertEqual(self.scene.base_map_corners_lla, frame)


class TestGenerateMeshGlbOverride(CommitBaseSetup):
  """Generate Mesh asks before replacing an applied GLB map."""

  def _generate_mesh(self, data=None):
    return self.client.post(reverse('generate_mesh', kwargs={'pk': self.scene.id}), data or {})

  @patch('manager.mesh_generator.MeshGenerator.startMeshGeneration')
  def test_generate_mesh_asks_before_replacing_an_applied_glb(self, start_mock):
    """Without override_glb: 409 and nothing starts. With it: generation starts and the GLB stays until finalize."""
    start_mock.return_value = {'success': True, 'request_id': 'req-1'}
    self._apply_stored_glb()
    resp = self._generate_mesh()
    self.assertEqual(resp.status_code, 409)
    self.assertTrue(json.loads(resp.content)['glb_applied'])
    start_mock.assert_not_called()
    self.scene.refresh_from_db()
    self.assertTrue(self.scene.use_glb_map)

    resp = self._generate_mesh({'override_glb': 'true'})
    self.assertEqual(resp.status_code, 200)
    start_mock.assert_called_once()
    self.scene.refresh_from_db()
    self.assertTrue(self.scene.use_glb_map)

  @patch('manager.mesh_generator.MeshGenerator.startMeshGeneration')
  def test_generate_mesh_without_applied_glb_is_not_guarded(self, start_mock):
    start_mock.return_value = {'success': True, 'request_id': 'req-2'}
    resp = self._generate_mesh()
    self.assertEqual(resp.status_code, 200)
    start_mock.assert_called_once()


class TestScenePagesMapImage(TestCase):
  """Scene pages show a map image only when the map file is an image."""

  def setUp(self):
    self.user = User.objects.create_superuser("admin", "admin@intel.com", "pass")
    self.client.force_login(self.user)

  def _scene_with_map(self, map_name):
    scene = Scene.objects.create(name=map_name, map_type="geospatial_map")
    Scene.objects.filter(pk=scene.pk).update(map=map_name)
    scene.refresh_from_db()
    return scene

  def test_map_without_thumbnail_is_rendered_only_when_it_is_an_image(self):
    """A GLB map is not shown as an image on the scene pages; a PNG map is."""
    for map_name, shown in (("pages_scene.glb", False), ("pages_scene.png", True)):
      scene = self._scene_with_map(map_name)
      for url in (reverse('sceneDetail', args=[scene.id]), reverse('index')):
        with self.subTest(map=map_name, url=url):
          resp = self.client.get(url)
          self.assertEqual(resp.status_code, 200)
          if shown:
            self.assertContains(resp, f'src="{scene.map.url}"')
          else:
            self.assertNotContains(resp, f'src="{scene.map.url}"')

  def _map_origin(self, scene):
    html = self.client.get(reverse('sceneDetail', args=[scene.id])).content.decode()
    value = re.search(r'id="map-origin"\s+value="([^"]*)"', html).group(1)
    return [float(v) for v in value.split(',')]

  def test_applied_glb_page_offsets_the_map_origin_to_the_model_corner(self):
    """The 2D page gets the model's SW corner in the frame, so regions are stored in the frame."""
    scene = self._scene_with_map("pages_scene.png")
    frame = localFootprintCornersLLA(37.38689, -121.96411, 0.0, 100.0, 100.0).tolist()
    model = localFootprintCornersLLA(37.38689, -121.96411, 0.0, 40.0, 20.0).tolist()
    Scene.objects.filter(pk=scene.pk).update(
      use_glb_map=True, base_map_corners_lla=frame, map_corners_lla=model)
    x, y = self._map_origin(scene)
    self.assertAlmostEqual(x, 30.0, places=2)
    self.assertAlmostEqual(y, 40.0, places=2)

  def test_unapplied_page_keeps_the_image_origin(self):
    scene = self._scene_with_map("pages_scene.png")
    self.assertEqual(self._map_origin(scene), [0.0, 0.0])
