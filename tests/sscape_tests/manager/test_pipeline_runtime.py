# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import hashlib
import re
import uuid
from datetime import timedelta
from threading import Event, Thread
from unittest.mock import patch
from uuid import UUID

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.db import DatabaseError, connection, connections, transaction
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase, \
  override_settings, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from manager.dlsps import (
  DLSPSBadRequestError,
  DLSPSConflictError,
  DLSPSError,
  DLSPSNotFoundError,
  DLSPSUnavailableError,
  PipelineState,
  PipelineStatus,
  PipelineSummary as DLSPSPipelineSummary,
)
from manager.forms import CamCalibrateForm
from manager import pipeline_runtime
from manager.serializers import CamSerializer
from manager.models import Cam, PendingDLSPSStop, Pipeline, Scene, Sensor
from manager.pipeline_runtime import (
  MAX_FILTER_TAG_LENGTH,
  MAX_FILTER_TAGS,
  MAX_PENDING_STOP_ATTEMPTS,
  RESTART_CONFIG,
  PipelineSyncError,
  TagFilter,
  bind_pipeline_to_camera,
  launch_marker,
  parse_tag_filter,
  reconcile_camera_pipeline,
  retry_pending_stops,
  stop_all_camera_instances,
  sync_vippet_pipelines,
)
from manager.vippet import (
  PipelineSummary,
  PipelineVariant,
  ViPPETBadRequestError,
  ViPPETUnavailableError,
)

OLD_ID = UUID('11111111-1111-4111-8111-111111111111')
NEW_ID = UUID('22222222-2222-4222-8222-222222222222')


def summary(pipeline_id, name, *variants, tags=()):
  return PipelineSummary(id=pipeline_id, name=name, description='', tags=tuple(tags),
                         variants=tuple(PipelineVariant(id=v, name=v.upper()) for v in variants))


RUNNING = PipelineState.RUNNING
QUEUED = PipelineState.QUEUED
RUNTIME_SETTINGS = {'ENABLE_MLOPS_FLOW': True, 'DLSPS_STOP_TIMEOUT_S': 0}
LAUNCH_MARKER_RE = re.compile(r' identity name=sscape-launch-[0-9a-f-]{36}$')


def pipeline_status(instance_id, state, message=''):
  return PipelineStatus(id=str(instance_id), state=state, avg_fps=0.0, frame_fps=0.0,
                        frame_interval=0.0, start_time=None, first_frame_time=None,
                        elapsed_time=None, message=message)


class MockedClientsMixin:
  """Patch the ViPPET and DLSPS clients where pipeline_runtime looks them up.

  The DLSPS mock keeps instance states in ``self.instances`` like DLSPS does: a stop is only
  accepted for RUNNING/RESTARTING instances and moves them to ``self.state_after_stop``.
  """

  def setUp(self):
    super().setUp()
    self.vippet_cls = self._patch('manager.pipeline_runtime.ViPPETClient', autospec=True)
    self.vippet = self.vippet_cls.return_value
    self.vippet_strings = {}
    self.vippet.get_pipeline_string.side_effect = (
      lambda pipeline_id, variant_id: self.vippet_strings[(pipeline_id, variant_id)])
    self.dlsps_cls = self._patch('manager.pipeline_runtime.DLSPSClient', autospec=True)
    self.dlsps = self.dlsps_cls.return_value
    self.dlsps.__enter__.return_value = self.dlsps
    self.instances = {}
    self.launches = {}
    self.state_after_stop = PipelineState.ABORTED
    # Older DLSPS versions reject a stop of a QUEUED instance; newer ones also stop those.
    self.stoppable_states = {RUNNING, PipelineState.RESTARTING}
    self.dlsps.create_pipeline.side_effect = self._fake_create
    self.dlsps.delete_pipeline.side_effect = self._fake_delete
    self.dlsps.get_pipeline_status.side_effect = self._fake_status
    self.dlsps.get_pipeline.side_effect = self._fake_summary
    self.dlsps.list_pipeline_statuses.side_effect = (
      lambda: [self._fake_status(instance_id) for instance_id in self.instances])
    self._patch('manager.models.sendUpdateCommand')

  def _fake_create(self, pipeline, **_kwargs):
    instance_id = NEW_ID if NEW_ID not in self.instances else uuid.uuid4()
    self.instances[instance_id] = (RUNNING, '')
    self.launches[instance_id] = pipeline
    return str(instance_id)

  def _fake_summary(self, instance_id):
    instance_id = UUID(str(instance_id))
    status = self._fake_status(instance_id)
    return DLSPSPipelineSummary(**vars(status), launch_command=self.launches.get(instance_id))

  def _fake_delete(self, instance_id):
    instance_id = UUID(str(instance_id))
    if instance_id not in self.instances:
      raise DLSPSNotFoundError('gone')
    if self.instances[instance_id][0] not in self.stoppable_states:
      raise DLSPSConflictError('not running')
    self.instances[instance_id] = (self.state_after_stop, '')
    return str(instance_id)

  def _fake_status(self, instance_id):
    instance_id = UUID(str(instance_id))
    if instance_id not in self.instances:
      raise DLSPSNotFoundError('gone')
    return pipeline_status(instance_id, *self.instances[instance_id])

  def _patch(self, target, **kwargs):
    patcher = patch(target, **kwargs)
    mocked = patcher.start()
    self.addCleanup(patcher.stop)
    return mocked

  def set_vippet(self, summaries, strings):
    self.vippet.get_pipelines.return_value = summaries
    self.vippet_strings.update(strings)

  def make_camera(self, pipeline=None, instance_id=None, state=RUNNING, message='', **kwargs):
    """Create a camera; with ``instance_id`` it runs ``pipeline`` in DLSPS in ``state``."""
    camera = Cam.objects.create(sensor_id=kwargs.pop('sensor_id', 'runtime-cam'),
                                name=kwargs.pop('name', 'Runtime'), pipeline=pipeline,
                                **kwargs)
    if instance_id is not None:
      digest = None
      if pipeline is not None:
        bound = bind_pipeline_to_camera(pipeline.pipeline, camera.sensor_id)
        digest = hashlib.sha256(bound.encode()).hexdigest()
        self.launches[instance_id] = bound
      Cam.objects.filter(pk=camera.pk).update(dlsps_instance_id=instance_id,
                                              dlsps_pipeline_digest=digest)
      if state is not None:
        self.instances[instance_id] = (state, message)
    return camera

  def instance_id_of(self, camera):
    return Cam.objects.get(pk=camera.pk).dlsps_instance_id

  def started_pipelines(self):
    """Launch strings sent to DLSPS, each checked for its launch marker, without the marker."""
    started = []
    for call in self.dlsps.create_pipeline.call_args_list:
      self.assertEqual(call.kwargs, {'restart_config': RESTART_CONFIG})
      launch = call.args[0]
      self.assertRegex(launch, LAUNCH_MARKER_RE)
      started.append(LAUNCH_MARKER_RE.sub('', launch))
    return started

  def run_instance_of_launch(self, camera, instance_id, pipeline='first ! fakesink'):
    """Make ``instance_id`` a live DLSPS instance of the camera's last launch attempt."""
    launch_id = Cam.objects.get(pk=camera.pk).dlsps_launch_id
    self.instances[instance_id] = (RUNNING, '')
    self.launches[instance_id] = pipeline + launch_marker(launch_id)

  def fail_start_without_creating(self):
    self.dlsps.create_pipeline.side_effect = DLSPSUnavailableError('connection reset')


@override_settings(**RUNTIME_SETTINGS)
class ViPPETSyncTests(MockedClientsMixin, TransactionTestCase):

  def test_creates_one_pipeline_per_variant(self):
    self.set_vippet([summary('people', 'People', 'cpu', 'gpu')],
                    {('people', 'cpu'): 'cpu ! fakesink', ('people', 'gpu'): 'gpu ! fakesink'})
    result = sync_vippet_pipelines()
    self.assertEqual(result.created, ['People (CPU)', 'People (GPU)'])
    self.assertEqual(
      list(Pipeline.objects.values_list('name', 'pipeline', 'vippet_pipeline_id')),
      [('People (CPU)', 'cpu ! fakesink', 'people/cpu'),
       ('People (GPU)', 'gpu ! fakesink', 'people/gpu')])
    self.vippet.__exit__.assert_called_once()

  def test_resync_updates_changed_and_counts_unchanged(self):
    Pipeline.objects.create(name='People (CPU)', pipeline='old', vippet_pipeline_id='people/cpu')
    Pipeline.objects.create(name='Old name', pipeline='gpu', vippet_pipeline_id='people/gpu')
    Pipeline.objects.create(name='People (NPU)', pipeline='npu', vippet_pipeline_id='people/npu')
    self.set_vippet([summary('people', 'People', 'cpu', 'gpu', 'npu')],
                    {('people', 'cpu'): 'new', ('people', 'gpu'): 'gpu',
                     ('people', 'npu'): 'npu'})
    result = sync_vippet_pipelines()
    self.assertEqual(result.created, [])
    self.assertEqual(result.updated, ['People (CPU)', 'People (GPU)'])
    self.assertEqual(result.unchanged, 1)
    self.assertEqual(Pipeline.objects.get(vippet_pipeline_id='people/cpu').pipeline, 'new')
    self.assertEqual(Pipeline.objects.get(vippet_pipeline_id='people/gpu').name, 'People (GPU)')

  def test_stale_and_manual_pipelines_are_kept(self):
    Pipeline.objects.create(name='Gone (CPU)', pipeline='a', vippet_pipeline_id='gone/cpu')
    Pipeline.objects.create(name='Manual', pipeline='b')
    self.set_vippet([], {})
    sync_vippet_pipelines()
    self.assertEqual(Pipeline.objects.count(), 2)

  def test_name_clash_with_other_pipeline_is_skipped(self):
    manual = Pipeline.objects.create(name='People (CPU)', pipeline='manual')
    self.set_vippet([summary('people', 'People', 'cpu', 'gpu')],
                    {('people', 'cpu'): 'cpu', ('people', 'gpu'): 'gpu'})
    result = sync_vippet_pipelines()
    self.assertEqual(result.created, ['People (GPU)'])
    self.assertEqual(len(result.skipped), 1)
    self.assertIn('People (CPU)', result.skipped[0])
    manual.refresh_from_db()
    self.assertEqual((manual.pipeline, manual.vippet_pipeline_id), ('manual', None))

  def test_duplicate_names_within_vippet_keep_first(self):
    self.set_vippet([summary('a', 'Same', 'cpu'), summary('b', 'Same', 'cpu')],
                    {('a', 'cpu'): 'a', ('b', 'cpu'): 'b'})
    result = sync_vippet_pipelines()
    self.assertEqual(result.created, ['Same (CPU)'])
    self.assertEqual(len(result.skipped), 1)
    self.assertEqual(Pipeline.objects.get().vippet_pipeline_id, 'a/cpu')

  def test_too_long_name_is_skipped(self):
    self.set_vippet([summary('long', 'x' * 200, 'cpu')], {('long', 'cpu'): 'cpu'})
    result = sync_vippet_pipelines()
    self.assertEqual(result.created, [])
    self.assertIn('exceeds 200 characters', result.skipped[0])
    self.assertFalse(Pipeline.objects.exists())

  def test_variant_failure_is_skipped_and_others_stored(self):
    def get_pipeline_string(_pipeline_id, variant_id):
      if variant_id == 'cpu':
        raise ViPPETBadRequestError('cannot convert')
      return 'gpu'
    self.set_vippet([summary('people', 'People', 'cpu', 'gpu')], {})
    self.vippet.get_pipeline_string.side_effect = get_pipeline_string
    result = sync_vippet_pipelines()
    self.assertEqual(result.created, ['People (GPU)'])
    self.assertEqual(result.skipped, ['People (CPU): could not fetch its pipeline string'])

  def test_not_configured_raises_without_changes(self):
    self.vippet_cls.side_effect = ValueError('no url')
    with self.assertRaisesRegex(PipelineSyncError, 'VIPPET_URL'):
      sync_vippet_pipelines()
    self.assertFalse(Pipeline.objects.exists())

  def test_list_failure_raises_without_changes(self):
    self.vippet.get_pipelines.side_effect = ViPPETUnavailableError('down')
    with self.assertRaises(PipelineSyncError):
      sync_vippet_pipelines()
    self.assertFalse(Pipeline.objects.exists())
    self.vippet.__exit__.assert_called_once()

  def test_changed_string_restarts_assigned_camera(self):
    pipeline = Pipeline.objects.create(name='People (CPU)', pipeline='old',
                                       vippet_pipeline_id='people/cpu')
    camera = self.make_camera(pipeline=pipeline, instance_id=OLD_ID)
    self.set_vippet([summary('people', 'People', 'cpu')], {('people', 'cpu'): 'new'})
    result = sync_vippet_pipelines()
    self.assertEqual(result.warnings, [])
    self.dlsps.delete_pipeline.assert_called_once_with(OLD_ID)
    self.assertEqual(self.started_pipelines(), ['new'])
    self.assertEqual(self.instance_id_of(camera), NEW_ID)

  def test_sync_reports_immediate_reconciliation_warning_once(self):
    pipeline = Pipeline.objects.create(name='People (CPU)', pipeline='old',
                                       vippet_pipeline_id='people/cpu')
    self.make_camera(pipeline=pipeline, instance_id=OLD_ID)
    self.set_vippet([summary('people', 'People', 'cpu')], {('people', 'cpu'): 'new'})
    self.dlsps.create_pipeline.side_effect = DLSPSBadRequestError('invalid pipeline')
    reported = []
    result = sync_vippet_pipelines(on_warnings=reported.extend)
    self.assertEqual(result.warnings, reported)
    self.assertEqual(len(reported), 1)
    self.assertIn('failed to start pipeline', reported[0])

  def test_rename_only_does_not_restart_camera(self):
    pipeline = Pipeline.objects.create(name='Old', pipeline='same',
                                       vippet_pipeline_id='people/cpu')
    self.make_camera(pipeline=pipeline, instance_id=OLD_ID)
    self.set_vippet([summary('people', 'People', 'cpu')], {('people', 'cpu'): 'same'})
    sync_vippet_pipelines()
    self.dlsps_cls.assert_not_called()


@override_settings(ENABLE_MLOPS_FLOW=True)
class PipelineSyncViewTests(MockedClientsMixin, TestCase):

  @classmethod
  def setUpTestData(cls):
    cls.admin = get_user_model().objects.create_user(
      username='sync-admin', is_staff=True, is_superuser=True)
    cls.reader = get_user_model().objects.create_user(username='sync-reader')

  def setUp(self):
    super().setUp()
    self.client.force_login(self.admin)
    self.api = APIClient()
    self.api.force_authenticate(user=self.admin)
    self.url = '/api/v1/pipelines/sync'

  def test_sync_button_only_for_superuser(self):
    page = self.client.get(reverse('pipelines'))
    self.assertContains(page, 'id="ss-spa-root"')
    self.assertContains(page, 'ui/spa.js')
    self.assertEqual(self.api.get('/api/v1/pipelines').status_code, 200)
    self.client.force_login(self.reader)
    self.assertEqual(self.client.get(reverse('pipelines')).status_code, 403)
    reader_api = APIClient()
    reader_api.force_authenticate(user=self.reader)
    self.assertEqual(reader_api.post(self.url, {}, format='json').status_code, 403)

  def test_sync_reports_summary_on_pipeline_list(self):
    Pipeline.objects.create(name='Clash (CPU)', pipeline='manual')
    self.set_vippet([summary('people', 'People', 'cpu'), summary('clash', 'Clash', 'cpu')],
                    {('people', 'cpu'): 'cpu', ('clash', 'cpu'): 'cpu'})
    response = self.api.post(self.url, {}, format='json')
    self.assertEqual(response.status_code, 200, response.data)
    self.assertEqual(response.data['summary'],
                     'Synced with ViPPET: 1 created, 0 updated, 0 unchanged.')
    self.assertTrue(any('Clash (CPU): another pipeline already uses this name' in s
                        for s in response.data['skipped']))
    self.assertTrue(Pipeline.objects.filter(vippet_pipeline_id='people/cpu').exists())

  def test_sync_error_is_shown(self):
    self.vippet_cls.side_effect = ValueError('no url')
    response = self.api.post(self.url, {}, format='json')
    self.assertEqual(response.status_code, 502)
    self.assertIn('ViPPET is not configured', response.data['error'])

  def test_message_content_is_escaped(self):
    self.set_vippet([summary('x', '<script>alert(1)</script>', 'cpu')], {('x', 'cpu'): 'cpu'})
    Pipeline.objects.create(name='<script>alert(1)</script> (CPU)', pipeline='manual')
    response = self.api.post(self.url, {}, format='json')
    self.assertEqual(response.status_code, 200, response.data)
    # JSON carries the raw name; React text-renders it. Skipped text must round-trip.
    self.assertTrue(any('<script>alert(1)</script>' in s for s in response.data['skipped']))

  def test_get_is_not_allowed(self):
    self.assertEqual(self.api.get(self.url).status_code, 405)
    self.vippet_cls.assert_not_called()

  def test_reader_is_forbidden(self):
    reader_api = APIClient()
    reader_api.force_authenticate(user=self.reader)
    self.assertEqual(reader_api.post(self.url, {}, format='json').status_code, 403)
    self.vippet_cls.assert_not_called()

  def test_anonymous_is_forbidden(self):
    anon = APIClient()
    self.assertEqual(anon.post(self.url, {}, format='json').status_code, 403)
    self.vippet_cls.assert_not_called()

  def test_csrf_is_required(self):
    client = Client(enforce_csrf_checks=True)
    client.force_login(self.admin)
    self.assertEqual(client.post(self.url, data='{}',
                                 content_type='application/json').status_code, 403)
    self.vippet_cls.assert_not_called()


class CameraFixturesMixin(MockedClientsMixin):
  """Superuser client, a scene and two unassigned pipelines."""

  def setUp(self):
    super().setUp()
    self.admin = get_user_model().objects.create_user(
      username='runtime-admin', is_staff=True, is_superuser=True)
    self.scene = Scene.objects.create(name='Runtime scene')
    self.first = Pipeline.objects.create(name='First', pipeline='first ! fakesink')
    self.second = Pipeline.objects.create(name='Second', pipeline='second ! fakesink')
    self.client.force_login(self.admin)
    self.rest = APIClient()
    self.rest.force_authenticate(user=self.admin)

  @staticmethod
  def calibrate_data(camera, **overrides):
    """Fields the calibrate sheet posts: the camera's current form values plus ``overrides``."""
    form = CamCalibrateForm(instance=camera)
    data = {name: form[name].value() for name in form.fields
            if form[name].value() not in (None, False)}
    data.update(overrides)
    return data

  def post_calibrate(self, camera, **overrides):
    """POST the embedded calibrate form, the only path that selects a camera's pipeline."""
    url = reverse('cam_calibrate', args=[camera.pk]) + '?embed=1'
    return self.client.post(url, self.calibrate_data(camera, **overrides))

  def update_camera(self, camera, pipeline):
    response = self.post_calibrate(camera, pipeline=pipeline.pk if pipeline else '')
    self.assertEqual(response.status_code, 200)
    self.assertTemplateUsed(response, 'cam/cam_calibrate_done.html')
    # Drop the stored messages so the next save in the same test reports only its own.
    self.client.cookies.pop('messages', None)
    return [str(m) for m in get_messages(response.wsgi_request)]


@override_settings(**RUNTIME_SETTINGS)
class CameraPipelineRuntimeTests(CameraFixturesMixin, TransactionTestCase):

  def test_create_with_pipeline_starts_instance_with_restarts(self):
    # The REST API has no pipeline field: create the camera, then select it on the calibrate sheet.
    data = {'sensor_id': 'new-cam', 'name': 'New', 'scene': str(self.scene.pk)}
    response = self.rest.post('/api/v1/camera', data, format='json')
    self.assertEqual(response.status_code, 201, response.content)
    self.dlsps_cls.assert_not_called()
    camera = Cam.objects.get(sensor_id='new-cam')
    self.assertEqual(self.update_camera(camera, self.first), [])
    self.assertEqual(self.started_pipelines(), ['first ! fakesink'])
    self.assertTrue(RESTART_CONFIG.enabled)
    camera = Cam.objects.get(sensor_id='new-cam')
    self.assertEqual(camera.dlsps_instance_id, NEW_ID)
    self.assertTrue(self.dlsps.create_pipeline.call_args.args[0].endswith(
      launch_marker(camera.dlsps_launch_id)))

  def test_start_binds_publish_element_to_camera(self):
    shared = Pipeline.objects.create(
      name='Shared', pipeline='src ! sscape_post_inference_data_publish name=dp ! fakesink')
    camera = self.make_camera(pipeline=shared, scene=self.scene, sensor_id='qcam1')
    reconcile_camera_pipeline(camera.pk)
    self.assertEqual(self.started_pipelines(), ['src ! sscape_post_inference_data_publish name=dp cameraid="qcam1" ! fakesink'])

  def test_create_without_pipeline_does_not_contact_dlsps(self):
    data = {'sensor_id': 'plain-cam', 'name': 'Plain', 'scene': str(self.scene.pk)}
    response = self.rest.post('/api/v1/camera', data, format='json')
    self.assertEqual(response.status_code, 201, response.content)
    self.dlsps_cls.assert_not_called()

  def test_changing_pipeline_restarts_instance(self):
    camera = self.make_camera(pipeline=self.first, instance_id=OLD_ID, scene=self.scene)
    self.assertEqual(self.update_camera(camera, self.second), [])
    self.dlsps.delete_pipeline.assert_called_once_with(OLD_ID)
    self.assertEqual(self.started_pipelines(), ['second ! fakesink'])
    self.assertEqual(self.instance_id_of(camera), NEW_ID)

  def test_clearing_pipeline_stops_instance(self):
    camera = self.make_camera(pipeline=self.first, instance_id=OLD_ID, scene=self.scene)
    self.assertEqual(self.update_camera(camera, None), [])
    self.dlsps.delete_pipeline.assert_called_once_with(OLD_ID)
    self.dlsps.create_pipeline.assert_not_called()
    self.assertIsNone(self.instance_id_of(camera))

  def test_unchanged_running_pipeline_is_left_alone(self):
    camera = self.make_camera(pipeline=self.first, instance_id=OLD_ID, scene=self.scene)
    self.update_camera(camera, self.first)
    self.dlsps.delete_pipeline.assert_not_called()
    self.dlsps.create_pipeline.assert_not_called()
    self.assertEqual(self.instance_id_of(camera), OLD_ID)

  def test_unchanged_pipeline_without_instance_is_retried(self):
    camera = self.make_camera(pipeline=self.first, scene=self.scene)
    self.update_camera(camera, self.first)
    self.dlsps.create_pipeline.assert_called_once()
    self.assertEqual(self.instance_id_of(camera), NEW_ID)

  def test_changing_camera_id_rebinds_running_pipeline(self):
    publishing = Pipeline.objects.create(
      name='Publishing', pipeline='src ! sscape_post_inference_data_publish ! fakesink')
    camera = self.make_camera(pipeline=publishing, instance_id=OLD_ID, scene=self.scene,
                              sensor_id='old-id')
    camera.sensor_id = 'new-id'
    self.assertEqual(self.update_camera(camera, publishing), [])
    self.dlsps.delete_pipeline.assert_called_once_with(OLD_ID)
    self.assertEqual(self.started_pipelines(), ['src ! sscape_post_inference_data_publish cameraid="new-id" ! fakesink'])

  def test_start_failure_saves_camera_and_warns(self):
    self.dlsps.create_pipeline.side_effect = DLSPSBadRequestError('invalid pipeline')
    camera = self.make_camera(scene=self.scene)
    warnings = self.update_camera(camera, self.first)
    self.assertEqual(len(warnings), 1)
    self.assertIn("failed to start pipeline 'First'", warnings[0])
    self.assertEqual(Cam.objects.get(pk=camera.pk).pipeline, self.first)
    self.assertIsNone(self.instance_id_of(camera))

  def test_validation_rejection_clears_intent_and_retries_without_lookup(self):
    self.dlsps.create_pipeline.side_effect = DLSPSError('validation error', status_code=422)
    camera = self.make_camera(pipeline=self.first)
    warnings = reconcile_camera_pipeline(camera.pk)
    self.assertIn("failed to start pipeline 'First'", warnings[0])
    camera.refresh_from_db()
    self.assertIsNone(camera.dlsps_launch_id)
    self.assertFalse(camera.dlsps_start_uncertain)
    self.dlsps.create_pipeline.side_effect = self._fake_create
    self.assertEqual(reconcile_camera_pipeline(camera.pk), [])
    self.dlsps.list_pipeline_statuses.assert_not_called()
    self.assertEqual(self.instance_id_of(camera), NEW_ID)

  def test_server_error_keeps_start_intent(self):
    self.dlsps.create_pipeline.side_effect = DLSPSError('server error', status_code=500)
    camera = self.make_camera(pipeline=self.first)
    self.assertIn('did not confirm the start', reconcile_camera_pipeline(camera.pk)[0])
    self.assertTrue(Cam.objects.get(pk=camera.pk).dlsps_start_uncertain)

  def test_rolled_back_camera_save_does_not_contact_dlsps(self):
    camera = self.make_camera(scene=self.scene)
    with self.assertRaisesRegex(RuntimeError, 'rollback'):
      with transaction.atomic():
        self.update_camera(camera, self.first)
        self.dlsps_cls.assert_not_called()
        raise RuntimeError('rollback')
    camera.refresh_from_db()
    self.assertIsNone(camera.pipeline)
    self.assertIsNone(camera.dlsps_launch_id)
    self.dlsps.create_pipeline.assert_not_called()

  def test_worker_exit_after_start_preserves_committed_launch_intent(self):
    camera = self.make_camera(pipeline=self.first)

    def start_then_exit(pipeline, **kwargs):
      current = Cam.objects.get(pk=camera.pk)
      self.assertTrue(current.dlsps_start_uncertain)
      self.assertTrue(pipeline.endswith(launch_marker(current.dlsps_launch_id)))
      self._fake_create(pipeline, **kwargs)
      raise SystemExit('worker exited after DLSPS accepted the start')

    self.dlsps.create_pipeline.side_effect = start_then_exit
    with self.assertRaises(SystemExit):
      reconcile_camera_pipeline(camera.pk)
    camera.refresh_from_db()
    self.assertTrue(camera.dlsps_start_uncertain)
    self.dlsps.create_pipeline.side_effect = self._fake_create
    self.assertEqual(reconcile_camera_pipeline(camera.pk), [])
    self.dlsps.create_pipeline.assert_called_once()
    self.assertEqual(self.instance_id_of(camera), NEW_ID)

  def test_failure_recording_response_preserves_committed_launch_intent(self):
    camera = self.make_camera(pipeline=self.first)
    set_runtime = pipeline_runtime._set_runtime

    def fail_recording(cam, instance_id, digest, launch_id=None):
      if instance_id is not None:
        raise RuntimeError('database write failed after DLSPS accepted the start')
      return set_runtime(cam, instance_id, digest, launch_id)

    with patch('manager.pipeline_runtime._set_runtime', side_effect=fail_recording):
      with self.assertRaisesRegex(RuntimeError, 'database write failed'):
        reconcile_camera_pipeline(camera.pk)
    camera.refresh_from_db()
    self.assertTrue(camera.dlsps_start_uncertain)
    self.assertEqual(reconcile_camera_pipeline(camera.pk), [])
    self.dlsps.create_pipeline.assert_called_once()
    self.assertEqual(self.instance_id_of(camera), NEW_ID)

  def test_concurrent_reconcile_cannot_start_a_superseded_intent(self):
    camera = self.make_camera(pipeline=self.first)
    start_prepared = pipeline_runtime._start_prepared_pipeline
    interleaved = False

    def reconcile_first(client, cam_pk, launch_id):
      nonlocal interleaved
      if not interleaved:
        interleaved = True
        self.assertTrue(Cam.objects.get(pk=cam_pk).dlsps_start_uncertain)
        self.assertEqual(reconcile_camera_pipeline(cam_pk), [])
      return start_prepared(client, cam_pk, launch_id)

    with patch('manager.pipeline_runtime._start_prepared_pipeline', side_effect=reconcile_first):
      self.assertEqual(reconcile_camera_pipeline(camera.pk), [])
    self.dlsps.create_pipeline.assert_called_once()
    self.assertEqual(self.instance_id_of(camera), NEW_ID)

  @skipUnlessDBFeature('has_select_for_update')
  def test_concurrent_save_waits_for_inflight_start(self):
    camera = self.make_camera(pipeline=self.first)
    start_entered, release_start, save_waiting, save_acquired = (Event() for _ in range(4))
    errors = []

    def slow_start(pipeline, **kwargs):
      if not start_entered.is_set():
        start_entered.set()
        if not release_start.wait(10):
          raise RuntimeError('timed out waiting to release the start')
      return self._fake_create(pipeline, **kwargs)

    def change_selection():
      with transaction.atomic():
        save_waiting.set()
        current = Cam.objects.select_for_update().get(pk=camera.pk)
        save_acquired.set()
        current.pipeline = self.second
        current.save(update_fields=['pipeline'])
        reconcile_camera_pipeline(current.pk)

    def run(action):
      try:
        action()
      except Exception as error:
        errors.append(error)
      finally:
        connections.close_all()

    self.dlsps.create_pipeline.side_effect = slow_start
    starter = Thread(target=run, args=(lambda: reconcile_camera_pipeline(camera.pk),))
    saver = Thread(target=run, args=(change_selection,))
    try:
      starter.start()
      self.assertTrue(start_entered.wait(10), errors)
      saver.start()
      self.assertTrue(save_waiting.wait(10), errors)
      self.assertFalse(save_acquired.wait(0.2), 'camera save did not wait for the start lock')
    finally:
      release_start.set()
      if starter.ident is not None:
        starter.join(10)
      if saver.ident is not None:
        saver.join(10)
    self.assertFalse(starter.is_alive())
    self.assertFalse(saver.is_alive())
    self.assertEqual(errors, [])
    self.assertEqual(self.started_pipelines(), ['first ! fakesink', 'second ! fakesink'])
    self.assertEqual(self.instances[NEW_ID][0], PipelineState.ABORTED)
    running = [instance_id for instance_id, (state, _message) in self.instances.items()
               if state == RUNNING]
    self.assertEqual(running, [self.instance_id_of(camera)])

  def test_deleted_camera_cannot_start_a_prepared_intent(self):
    camera = self.make_camera(pipeline=self.first)
    start_prepared = pipeline_runtime._start_prepared_pipeline

    def delete_first(client, cam_pk, launch_id):
      Cam.objects.get(pk=cam_pk).delete()
      return start_prepared(client, cam_pk, launch_id)

    with patch('manager.pipeline_runtime._start_prepared_pipeline', side_effect=delete_first):
      self.assertEqual(reconcile_camera_pipeline(camera.pk), [])
    self.dlsps.create_pipeline.assert_not_called()
    self.assertFalse(PendingDLSPSStop.objects.exists())

  def test_changed_selection_does_not_start_a_stale_intent(self):
    camera = self.make_camera(pipeline=self.first)
    start_prepared = pipeline_runtime._start_prepared_pipeline

    def change_first(client, cam_pk, launch_id):
      Cam.objects.filter(pk=cam_pk).update(pipeline=self.second)
      return start_prepared(client, cam_pk, launch_id)

    with patch('manager.pipeline_runtime._start_prepared_pipeline', side_effect=change_first):
      self.assertIn('pipeline changed', reconcile_camera_pipeline(camera.pk)[0])
    self.dlsps.create_pipeline.assert_not_called()
    self.assertEqual(reconcile_camera_pipeline(camera.pk), [])
    self.assertEqual(self.started_pipelines(), ['second ! fakesink'])

  def test_unanswered_start_is_adopted_instead_of_started_again(self):
    def start_without_answer(pipeline, **kwargs):
      self._fake_create(pipeline, **kwargs)
      raise DLSPSUnavailableError('read timeout')
    self.dlsps.create_pipeline.side_effect = start_without_answer
    camera = self.make_camera(scene=self.scene)
    warnings = self.update_camera(camera, self.first)
    self.assertIn('did not confirm the start', warnings[0])
    self.assertTrue(Cam.objects.get(pk=camera.pk).dlsps_start_uncertain)
    self.assertIsNone(self.instance_id_of(camera))
    self.assertEqual(self.update_camera(camera, self.first), [])
    self.dlsps.create_pipeline.assert_called_once()
    camera = Cam.objects.get(pk=camera.pk)
    self.assertEqual((camera.dlsps_instance_id, camera.dlsps_start_uncertain), (NEW_ID, False))

  def test_unanswered_start_that_created_nothing_is_retried(self):
    self.dlsps.create_pipeline.side_effect = ['not-a-uuid', str(NEW_ID)]
    camera = self.make_camera(pipeline=self.first, scene=self.scene)
    self.assertEqual(len(reconcile_camera_pipeline(camera.pk)), 1)
    self.assertTrue(Cam.objects.get(pk=camera.pk).dlsps_start_uncertain)
    self.assertEqual(reconcile_camera_pipeline(camera.pk), [])
    self.assertEqual(self.dlsps.create_pipeline.call_count, 2)
    self.assertEqual(self.instance_id_of(camera), NEW_ID)

  def test_unanswered_start_is_not_repeated_while_dlsps_cannot_be_checked(self):
    self.dlsps.create_pipeline.side_effect = DLSPSUnavailableError('read timeout')
    camera = self.make_camera(pipeline=self.first, scene=self.scene)
    reconcile_camera_pipeline(camera.pk)
    self.dlsps.list_pipeline_statuses.side_effect = DLSPSUnavailableError('down')
    warnings = reconcile_camera_pipeline(camera.pk)
    self.assertIn('could not check whether its last pipeline start reached', warnings[0])
    self.dlsps.create_pipeline.assert_called_once()
    self.assertTrue(Cam.objects.get(pk=camera.pk).dlsps_start_uncertain)

  def test_unconfirmed_stop_keeps_instance_and_skips_start(self):
    cases = {
      'stop request fails': lambda: setattr(self.dlsps.delete_pipeline, 'side_effect',
                                            DLSPSUnavailableError('down')),
      'stop still in progress': lambda: setattr(self, 'state_after_stop', RUNNING),
      'instance queued': lambda: self.instances.update({OLD_ID: (QUEUED, '')}),
    }
    for name, arrange in cases.items():
      with self.subTest(name):
        Cam.objects.all().delete()
        self.dlsps.reset_mock()
        camera = self.make_camera(pipeline=self.first, instance_id=OLD_ID, scene=self.scene)
        arrange()
        warnings = self.update_camera(camera, self.second)
        self.assertEqual(len(warnings), 1)
        self.assertIn('has not stopped yet', warnings[0])
        self.dlsps.create_pipeline.assert_not_called()
        self.assertEqual(self.instance_id_of(camera), OLD_ID)
        self.dlsps.delete_pipeline.side_effect = self._fake_delete
        self.state_after_stop = PipelineState.ABORTED

  def test_replacement_is_retried_after_unconfirmed_stop(self):
    camera = self.make_camera(pipeline=self.first, instance_id=OLD_ID, scene=self.scene)
    self.state_after_stop = RUNNING
    self.update_camera(camera, self.second)
    self.assertEqual(self.instance_id_of(camera), OLD_ID)
    self.state_after_stop = PipelineState.ABORTED
    self.assertEqual(self.update_camera(camera, self.second), [])
    self.assertEqual(self.started_pipelines(), ['second ! fakesink'])
    self.assertEqual(self.instance_id_of(camera), NEW_ID)

  def test_stop_waits_until_instance_ended(self):
    camera = self.make_camera(pipeline=self.first, instance_id=OLD_ID, scene=self.scene)
    self.state_after_stop = RUNNING
    sleep = self._patch('manager.pipeline_runtime.time.sleep', side_effect=(
      lambda _seconds: self.instances.update({OLD_ID: (PipelineState.ABORTED, '')})))
    with override_settings(DLSPS_STOP_TIMEOUT_S=5):
      self.assertEqual(self.update_camera(camera, self.second), [])
    sleep.assert_called_once()
    self.assertEqual(self.instance_id_of(camera), NEW_ID)

  def test_ended_instance_is_replaced(self):
    for state in (None, PipelineState.COMPLETED, PipelineState.ABORTED):
      with self.subTest(state=state):
        Cam.objects.all().delete()
        self.dlsps.reset_mock()
        self.instances.clear()
        camera = self.make_camera(pipeline=self.first, instance_id=OLD_ID, state=state)
        self.assertEqual(reconcile_camera_pipeline(camera.pk), [])
        self.dlsps.delete_pipeline.assert_not_called()
        self.dlsps.create_pipeline.assert_called_once()
        self.assertEqual(self.instance_id_of(camera), NEW_ID)

  def test_failed_instance_is_reported_and_restarted(self):
    camera = self.make_camera(pipeline=self.first, instance_id=OLD_ID, scene=self.scene,
                              state=PipelineState.ERROR, message='validation failed: bad model')
    warnings = self.update_camera(camera, self.first)
    self.assertEqual(len(warnings), 1)
    self.assertIn('previous DLSPS pipeline failed: validation failed: bad model', warnings[0])
    self.dlsps.create_pipeline.assert_called_once()
    self.assertEqual(self.instance_id_of(camera), NEW_ID)

  def test_unreachable_dlsps_keeps_instance(self):
    self.dlsps.get_pipeline_status.side_effect = DLSPSUnavailableError('down')
    camera = self.make_camera(pipeline=self.first, instance_id=OLD_ID, scene=self.scene)
    warnings = self.update_camera(camera, self.second)
    self.assertIn('could not check its DLSPS pipeline', warnings[0])
    self.dlsps.create_pipeline.assert_not_called()
    self.assertEqual(self.instance_id_of(camera), OLD_ID)

  def test_stale_camera_save_keeps_recorded_instance(self):
    camera = self.make_camera(pipeline=self.first, scene=self.scene)
    stale = Cam.objects.get(pk=camera.pk)
    reconcile_camera_pipeline(camera.pk)
    stale.name = 'Renamed'
    stale.save()
    camera = Cam.objects.get(pk=camera.pk)
    self.assertEqual((camera.name, camera.dlsps_instance_id), ('Renamed', NEW_ID))
    self.assertIsNotNone(camera.dlsps_pipeline_digest)

  def test_dlsps_not_configured_warns(self):
    self.dlsps_cls.side_effect = ValueError('no url')
    camera = self.make_camera(scene=self.scene)
    warnings = self.update_camera(camera, self.first)
    self.assertEqual(len(warnings), 1)
    self.assertIn('DLSPS is not configured (set DLSPS_URL)', warnings[0])
    self.assertEqual(Cam.objects.get(pk=camera.pk).pipeline, self.first)

  def test_warning_is_queued_for_the_user_after_save(self):
    self.dlsps_cls.side_effect = ValueError('no url')
    camera = self.make_camera(scene=self.scene)
    with patch.dict(connection.settings_dict, {'ATOMIC_REQUESTS': True}):
      response = self.post_calibrate(camera, pipeline=self.first.pk)
    self.assertTemplateUsed(response, 'cam/cam_calibrate_done.html')
    warnings = [str(m) for m in get_messages(response.wsgi_request)]
    self.assertEqual(len(warnings), 1)
    self.assertIn('DLSPS is not configured', warnings[0])
    self.assertEqual(Cam.objects.get(pk=camera.pk).pipeline, self.first)

  def test_camera_pipeline_api_shows_live_instance_state(self):
    camera = self.make_camera(pipeline=self.first, instance_id=OLD_ID, scene=self.scene,
                              state=PipelineState.ERROR, message='<b>bad model</b>')
    # React camera sheet reads live state from GET /api/v1/camera/<id>/pipeline.
    response = self.rest.get(f'/api/v1/camera/{camera.sensor_id}/pipeline')
    self.assertEqual(response.status_code, 200)
    self.assertEqual(response.data['dlspsInstanceId'], str(OLD_ID))
    self.assertEqual(response.data['status'], 'ERROR')
    self.assertEqual(response.data['message'], '<b>bad model</b>')
    self.dlsps.get_pipeline_status.side_effect = DLSPSUnavailableError('down')
    response = self.rest.get(f'/api/v1/camera/{camera.sensor_id}/pipeline')
    self.assertEqual(response.status_code, 200)
    self.assertEqual(response.data['status'], 'UNKNOWN')

  def test_queued_instance_is_replaced_when_dlsps_can_stop_it(self):
    self.stoppable_states.add(QUEUED)
    camera = self.make_camera(pipeline=self.first, instance_id=OLD_ID, scene=self.scene,
                              state=QUEUED)
    self.assertEqual(self.update_camera(camera, self.second), [])
    self.assertEqual(self.instances[OLD_ID][0], PipelineState.ABORTED)
    self.assertEqual(self.started_pipelines(), ['second ! fakesink'])

  def test_unanswered_start_does_not_adopt_other_cameras_identical_pipeline(self):
    twin = Pipeline.objects.create(name='Twin', pipeline='first ! fakesink')
    other = self.make_camera(pipeline=twin, sensor_id='other-cam', name='Other')
    reconcile_camera_pipeline(other.pk)
    camera = self.make_camera(pipeline=self.first, scene=self.scene)
    self.fail_start_without_creating()
    reconcile_camera_pipeline(camera.pk)
    self.dlsps.create_pipeline.side_effect = self._fake_create
    self.assertEqual(reconcile_camera_pipeline(camera.pk), [])
    self.assertNotIn(self.instance_id_of(camera), (None, NEW_ID))
    self.assertEqual(self.instance_id_of(other), NEW_ID)
    self.assertEqual(self.instances[NEW_ID][0], RUNNING)

  def test_unanswered_start_only_adopts_its_own_launch(self):
    camera = self.make_camera(pipeline=self.first, scene=self.scene)
    self.fail_start_without_creating()
    reconcile_camera_pipeline(camera.pk)
    # Unrecorded instances running the same string: one without and one with another marker.
    self.instances[OLD_ID] = (RUNNING, '')
    self.launches[OLD_ID] = 'first ! fakesink'
    third_id = uuid.uuid4()
    self.instances[third_id] = (RUNNING, '')
    self.launches[third_id] = 'first ! fakesink' + launch_marker(uuid.uuid4())
    self.dlsps.create_pipeline.side_effect = self._fake_create
    self.assertEqual(reconcile_camera_pipeline(camera.pk), [])
    self.assertEqual(self.instance_id_of(camera), NEW_ID)

  def test_unanswered_start_does_not_adopt_instance_recorded_by_another_camera(self):
    camera = self.make_camera(pipeline=self.first, scene=self.scene)
    self.fail_start_without_creating()
    reconcile_camera_pipeline(camera.pk)
    self.run_instance_of_launch(camera, OLD_ID)
    other = self.make_camera(sensor_id='other-cam', name='Other')
    Cam.objects.filter(pk=other.pk).update(dlsps_instance_id=OLD_ID)
    self.dlsps.create_pipeline.side_effect = self._fake_create
    self.assertEqual(reconcile_camera_pipeline(camera.pk), [])
    self.assertEqual(self.instance_id_of(camera), NEW_ID)
    self.assertEqual(self.instance_id_of(other), OLD_ID)

  def test_unanswered_start_is_kept_while_a_live_instance_has_no_launch_command(self):
    camera = self.make_camera(pipeline=self.first, scene=self.scene)
    self.fail_start_without_creating()
    reconcile_camera_pipeline(camera.pk)
    self.instances[OLD_ID] = (RUNNING, '')
    warnings = reconcile_camera_pipeline(camera.pk)
    self.assertIn('could not check whether its last pipeline start reached', warnings[0])
    self.assertEqual(self.dlsps.create_pipeline.call_count, 1)
    self.assertTrue(Cam.objects.get(pk=camera.pk).dlsps_start_uncertain)

  def test_unanswered_start_finds_its_marker_after_missing_launch_metadata(self):
    camera = self.make_camera(pipeline=self.first)
    self.fail_start_without_creating()
    reconcile_camera_pipeline(camera.pk)
    self.instances[OLD_ID] = (RUNNING, '')
    self.run_instance_of_launch(camera, NEW_ID)
    self.assertEqual(reconcile_camera_pipeline(camera.pk), [])
    self.dlsps.create_pipeline.assert_called_once()
    self.assertEqual(self.instance_id_of(camera), NEW_ID)

  def test_unanswered_start_with_malformed_live_id_warns_and_preserves_intent(self):
    camera = self.make_camera(pipeline=self.first, scene=self.scene)
    self.fail_start_without_creating()
    reconcile_camera_pipeline(camera.pk)
    camera.refresh_from_db()
    intent = (camera.dlsps_launch_id, camera.dlsps_pipeline_digest)
    self.dlsps.list_pipeline_statuses.side_effect = None
    self.dlsps.list_pipeline_statuses.return_value = [pipeline_status('invalid-id', RUNNING)]
    with patch('manager.pipeline_runtime.log.error') as error:
      warnings = self.update_camera(camera, self.first)
    self.assertIn('could not check whether its last pipeline start reached', warnings[0])
    self.assertIn('invalid-id', error.call_args.args[0])
    camera.refresh_from_db()
    self.assertEqual((camera.dlsps_launch_id, camera.dlsps_pipeline_digest), intent)
    self.assertTrue(camera.dlsps_start_uncertain)
    self.dlsps.create_pipeline.assert_called_once()
    self.dlsps.get_pipeline.assert_not_called()
    self.dlsps.delete_pipeline.assert_not_called()

  def test_unanswered_start_finds_match_after_malformed_live_id(self):
    camera = self.make_camera(pipeline=self.first)
    self.fail_start_without_creating()
    reconcile_camera_pipeline(camera.pk)
    self.run_instance_of_launch(camera, NEW_ID)
    self.dlsps.list_pipeline_statuses.side_effect = None
    self.dlsps.list_pipeline_statuses.return_value = [
      pipeline_status('invalid-id', RUNNING), pipeline_status(NEW_ID, RUNNING)]
    self.assertEqual(reconcile_camera_pipeline(camera.pk), [])
    self.assertEqual(self.instance_id_of(camera), NEW_ID)
    self.dlsps.create_pipeline.assert_called_once()
    self.dlsps.get_pipeline.assert_called_once_with(NEW_ID)
    self.dlsps.delete_pipeline.assert_not_called()

  def test_unanswered_start_ignores_malformed_terminal_id(self):
    camera = self.make_camera(pipeline=self.first)
    self.fail_start_without_creating()
    reconcile_camera_pipeline(camera.pk)
    self.dlsps.create_pipeline.side_effect = self._fake_create
    self.dlsps.list_pipeline_statuses.side_effect = None
    self.dlsps.list_pipeline_statuses.return_value = [
      pipeline_status('invalid-id', PipelineState.ABORTED)]
    self.assertEqual(reconcile_camera_pipeline(camera.pk), [])
    self.assertEqual(self.instance_id_of(camera), NEW_ID)
    self.assertEqual(self.dlsps.create_pipeline.call_count, 2)
    self.dlsps.get_pipeline.assert_not_called()

  def test_camera_id_must_be_one_mqtt_topic_level(self):
    for sensor_id in ('cam#1', 'a/b', 'a+b'):
      with self.subTest(sensor_id=sensor_id):
        data = {'sensor_id': sensor_id, 'name': f'Bad {sensor_id}', 'scene': str(self.scene.pk)}
        response = self.rest.post('/api/v1/camera', data, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('MQTT topic segment', response.content.decode())
        self.assertFalse(Cam.objects.filter(name=data['name']).exists())
    camera = self.make_camera(pipeline=self.first, instance_id=OLD_ID, scene=self.scene)
    response = self.rest.put('/api/v1/camera/runtime-cam', {'name': camera.name,
                                                           'sensor_id': 'bad/id'}, format='json')
    self.assertEqual(response.status_code, 400)
    self.assertIn('MQTT topic segment', response.content.decode())
    camera.sensor_id = 'bad/id'
    response = self.post_calibrate(camera, pipeline=self.first.pk)
    self.assertTemplateNotUsed(response, 'cam/cam_calibrate_done.html')
    self.assertContains(response, 'MQTT topic segment')
    self.assertEqual(Cam.objects.get(pk=camera.pk).sensor_id, 'runtime-cam')
    self.dlsps.create_pipeline.assert_not_called()
    self.dlsps.delete_pipeline.assert_not_called()

  def test_stale_rest_update_keeps_concurrently_selected_pipeline(self):
    camera = self.make_camera(pipeline=self.first, instance_id=OLD_ID, scene=self.scene)
    stale = Cam.objects.get(pk=camera.pk)
    self.update_camera(camera, self.second)
    serializer = CamSerializer(stale, data={'name': 'Renamed'}, partial=True)
    self.assertTrue(serializer.is_valid(), serializer.errors)
    serializer.save()
    camera = Cam.objects.get(pk=camera.pk)
    self.assertEqual((camera.name, camera.pipeline), ('Renamed', self.second))
    self.assertEqual(camera.dlsps_instance_id, NEW_ID)

  @skipUnlessDBFeature('has_select_for_update')
  def test_concurrent_ui_and_stale_rest_saves_keep_the_latest_pipeline(self):
    camera = self.make_camera(pipeline=self.first, instance_id=OLD_ID, scene=self.scene)
    stale = Cam.objects.get(pk=camera.pk)
    serializer = CamSerializer(stale, data={'name': 'Renamed'}, partial=True)
    self.assertTrue(serializer.is_valid(), serializer.errors)
    ui_locked, release_ui, rest_waiting, rest_finished = (Event() for _ in range(4))
    errors = []
    form_save = CamCalibrateForm.save

    def wait_in_ui(form, *args, **kwargs):
      ui_locked.set()
      if not release_ui.wait(10):
        raise RuntimeError('timed out waiting to release the UI save')
      return form_save(form, *args, **kwargs)

    def save_ui():
      client = Client()
      client.force_login(self.admin)
      url = reverse('cam_calibrate', args=[camera.pk]) + '?embed=1'
      response = client.post(url, self.calibrate_data(camera, pipeline=self.second.pk))
      if response.status_code != 200 or 'Calibration saved' not in response.content.decode():
        raise AssertionError(f'camera calibrate returned {response.status_code}')

    def save_rest():
      rest_waiting.set()
      serializer.save()
      rest_finished.set()

    def run(action):
      try:
        action()
      except Exception as error:
        errors.append(error)
      finally:
        connections.close_all()

    ui = Thread(target=run, args=(save_ui,))
    rest = Thread(target=run, args=(save_rest,))
    with patch.object(CamCalibrateForm, 'save', wait_in_ui):
      try:
        ui.start()
        self.assertTrue(ui_locked.wait(10), errors)
        rest.start()
        self.assertTrue(rest_waiting.wait(10), errors)
        self.assertFalse(rest_finished.wait(0.2), 'REST save did not wait for the UI lock')
      finally:
        release_ui.set()
        if ui.ident is not None:
          ui.join(10)
        if rest.ident is not None:
          rest.join(10)
    self.assertFalse(ui.is_alive())
    self.assertFalse(rest.is_alive())
    self.assertEqual(errors, [])
    camera.refresh_from_db()
    self.assertEqual((camera.name, camera.pipeline_id, camera.dlsps_instance_id),
                     ('Renamed', self.second.pk, NEW_ID))
    self.dlsps.delete_pipeline.assert_called_once_with(OLD_ID)
    self.assertEqual(self.started_pipelines(), ['second ! fakesink'])

  def test_stale_rest_rename_uses_locked_snapshot_only_when_enabled(self):
    for enabled in (False, True):
      with self.subTest(mlops_enabled=enabled), override_settings(ENABLE_MLOPS_FLOW=enabled):
        suffix = str(int(enabled))
        camera = self.make_camera(sensor_id=f'old-{suffix}', name=f'Old {suffix}')
        stale = Cam.objects.get(pk=camera.pk)
        Sensor.objects.filter(pk=camera.pk).update(sensor_id=f'middle-{suffix}',
                                                   name=f'Middle {suffix}')
        serializer = CamSerializer(stale, data={'sensor_id': f'new-{suffix}',
                                                'name': f'New {suffix}'}, partial=True)
        self.assertTrue(serializer.is_valid(), serializer.errors)
        with patch('manager.models.sendUpdateCommand') as notify:
          serializer.save()
        updates = [call.kwargs['camera_data'] for call in notify.call_args_list
                   if 'camera_data' in call.kwargs]
        self.assertEqual(len(updates), 1)
        previous = (f'middle-{suffix}', f'Middle {suffix}') if enabled else \
          (f'old-{suffix}', f'Old {suffix}')
        self.assertEqual((updates[0]['previous_sensor_id'], updates[0]['previous_name']), previous)
        self.assertEqual((updates[0]['sensor_id'], updates[0]['name']),
                         (f'new-{suffix}', f'New {suffix}'))

  def test_calibrate_page_selects_pipeline(self):
    camera = self.make_camera(scene=self.scene)
    response = self.post_calibrate(camera, pipeline=self.first.pk)
    self.assertEqual(response.status_code, 200)
    self.assertTemplateUsed(response, 'cam/cam_calibrate_done.html')
    self.assertEqual(self.started_pipelines(), ['first ! fakesink'])
    self.assertEqual(self.instance_id_of(camera), NEW_ID)


@override_settings(**RUNTIME_SETTINGS)
class PipelineLifecycleTests(CameraFixturesMixin, TransactionTestCase):

  def test_deleting_pipeline_stops_assigned_camera_after_commit(self):
    camera = self.make_camera(pipeline=self.first, instance_id=OLD_ID)
    other = self.make_camera(pipeline=self.second, instance_id=NEW_ID,
                             sensor_id='other-cam', name='Other')
    with transaction.atomic():
      response = self.rest.delete(f'/api/v1/pipelines/{self.first.pk}')
      self.assertEqual(response.status_code, 200, response.content)
      self.dlsps.delete_pipeline.assert_not_called()
    camera.refresh_from_db()
    self.assertIsNone(camera.pipeline_id)
    self.assertIsNone(camera.dlsps_instance_id)
    self.dlsps.delete_pipeline.assert_called_once_with(OLD_ID)
    other.refresh_from_db()
    self.assertEqual((other.pipeline_id, other.dlsps_instance_id), (self.second.pk, NEW_ID))

  def test_pipeline_deletion_keeps_unconfirmed_instance_and_warns(self):
    camera = self.make_camera(pipeline=self.first, instance_id=OLD_ID, state=QUEUED)
    response = self.rest.delete(f'/api/v1/pipelines/{self.first.pk}')
    camera.refresh_from_db()
    self.assertIsNone(camera.pipeline_id)
    self.assertEqual(camera.dlsps_instance_id, OLD_ID)
    self.assertIn('has not stopped yet', ' '.join(response.data.get('warnings') or []))

  def test_rolled_back_pipeline_deletion_does_not_stop_instance(self):
    camera = self.make_camera(pipeline=self.first, instance_id=OLD_ID)
    with self.assertRaisesRegex(RuntimeError, 'rollback'):
      with transaction.atomic():
        self.rest.delete(f'/api/v1/pipelines/{self.first.pk}')
        raise RuntimeError('rollback')
    camera.refresh_from_db()
    self.assertEqual(camera.pipeline_id, self.first.pk)
    self.assertTrue(Pipeline.objects.filter(pk=self.first.pk).exists())
    self.dlsps.delete_pipeline.assert_not_called()

  def test_pipeline_deletion_reconciles_latest_camera_selection(self):
    camera = self.make_camera(pipeline=self.first, instance_id=OLD_ID)
    with transaction.atomic():
      self.rest.delete(f'/api/v1/pipelines/{self.first.pk}')
      Cam.objects.filter(pk=camera.pk).update(pipeline=self.second)
    camera.refresh_from_db()
    self.assertEqual((camera.pipeline_id, camera.dlsps_instance_id), (self.second.pk, NEW_ID))
    self.dlsps.delete_pipeline.assert_called_once_with(OLD_ID)
    self.assertEqual(self.started_pipelines(), ['second ! fakesink'])

  def test_editing_assigned_pipeline_string_restarts_camera(self):
    pipeline = Pipeline.objects.create(name='Edited', pipeline='old ! fakesink')
    camera = self.make_camera(pipeline=pipeline, instance_id=OLD_ID)
    response = self.rest.put(f'/api/v1/pipelines/{pipeline.pk}',
                             {'name': 'Edited', 'pipeline': 'new ! fakesink'},
                             format='json')
    self.assertEqual(response.status_code, 200, response.content)
    self.dlsps.delete_pipeline.assert_called_once_with(OLD_ID)
    self.assertEqual(self.started_pipelines(), ['new ! fakesink'])
    self.assertEqual(self.instance_id_of(camera), NEW_ID)

  def test_renaming_assigned_pipeline_does_not_restart(self):
    pipeline = Pipeline.objects.create(name='Named', pipeline='same ! fakesink')
    self.make_camera(pipeline=pipeline, instance_id=OLD_ID)
    self.rest.put(f'/api/v1/pipelines/{pipeline.pk}',
                  {'name': 'Renamed', 'pipeline': 'same ! fakesink'}, format='json')
    self.dlsps_cls.assert_not_called()

  def test_deleting_camera_stops_instance_after_commit(self):
    camera = self.make_camera(pipeline=self.first, instance_id=OLD_ID)
    camera.refresh_from_db()
    with transaction.atomic():
      camera.delete()
      self.dlsps_cls.assert_not_called()
      self.assertTrue(PendingDLSPSStop.objects.filter(instance_id=OLD_ID).exists())
    self.dlsps.delete_pipeline.assert_called_once_with(OLD_ID)
    self.assertFalse(PendingDLSPSStop.objects.exists())

  def test_deletion_stop_does_not_wait_for_configured_timeout(self):
    camera = self.make_camera(pipeline=self.first, instance_id=OLD_ID)
    self.state_after_stop = RUNNING
    with override_settings(DLSPS_STOP_TIMEOUT_S=10):
      with patch('manager.pipeline_runtime._stop_and_confirm',
                 wraps=pipeline_runtime._stop_and_confirm) as stop:
        camera.delete()
    self.assertEqual(stop.call_args.kwargs['timeout_s'], 0)
    self.assertTrue(PendingDLSPSStop.objects.filter(instance_id=OLD_ID).exists())
    self.dlsps.delete_pipeline.assert_called_once_with(OLD_ID)

  def test_failed_deletion_stop_does_not_skip_controller_notification(self):
    camera = self.make_camera(pipeline=self.first, instance_id=OLD_ID)
    with patch('manager.pipeline_runtime.retry_pending_stops',
               side_effect=DatabaseError('stop retry failed')):
      with patch('manager.models.sendUpdateCommand') as notify:
        with self.assertLogs(level='ERROR') as logs:
          with transaction.atomic():
            camera.delete()
    self.assertIn('stop retry failed', '\n'.join(logs.output))
    notify.assert_called_once()
    self.assertEqual(notify.call_args.kwargs['camera_data']['action'], 'delete')
    self.assertTrue(PendingDLSPSStop.objects.filter(instance_id=OLD_ID).exists())

  def test_deleting_stale_camera_stops_instance_recorded_since_loading(self):
    for delete in ('instance', 'queryset', 'sensor cascade'):
      with self.subTest(delete=delete):
        self.dlsps.reset_mock()
        camera = self.make_camera(pipeline=self.first, sensor_id=delete[:20])
        stale = Cam.objects.get(pk=camera.pk)
        reconcile_camera_pipeline(camera.pk)
        with transaction.atomic():
          if delete == 'instance':
            stale.delete()
          elif delete == 'queryset':
            Cam.objects.filter(pk=camera.pk).delete()
          else:
            Sensor.objects.filter(pk=camera.pk).delete()
        self.dlsps.delete_pipeline.assert_called_once_with(NEW_ID)
        self.instances.clear()

  def test_rolled_back_delete_keeps_camera_and_instance(self):
    camera = self.make_camera(pipeline=self.first, instance_id=OLD_ID)
    camera_pk = camera.pk
    with self.assertRaisesRegex(RuntimeError, 'rollback'):
      with transaction.atomic():
        camera.delete()
        raise RuntimeError('rollback')
    self.dlsps.delete_pipeline.assert_not_called()
    self.assertFalse(PendingDLSPSStop.objects.exists())
    self.assertEqual(Cam.objects.get(pk=camera_pk).dlsps_instance_id, OLD_ID)

  def test_deleting_camera_with_unanswered_start_stops_matching_instance(self):
    self.dlsps.create_pipeline.side_effect = ['not-a-uuid']
    camera = self.make_camera(pipeline=self.first)
    reconcile_camera_pipeline(camera.pk)
    self.run_instance_of_launch(camera, OLD_ID)
    with transaction.atomic():
      camera.delete()
    self.dlsps.delete_pipeline.assert_called_once_with(OLD_ID)
    self.assertFalse(PendingDLSPSStop.objects.exists())

  def test_deleting_camera_without_instance_does_not_contact_dlsps(self):
    camera = self.make_camera(pipeline=self.first)
    with transaction.atomic():
      camera.delete()
    self.dlsps_cls.assert_not_called()

  def test_unconfirmed_stop_of_deleted_camera_is_retried(self):
    camera = self.make_camera(pipeline=self.first, instance_id=OLD_ID, state=QUEUED)
    camera.refresh_from_db()
    with transaction.atomic():
      camera.delete()
    self.assertEqual(self.instances[OLD_ID][0], QUEUED)
    self.assertTrue(PendingDLSPSStop.objects.filter(instance_id=OLD_ID).exists())
    self.instances[OLD_ID] = (RUNNING, '')
    retry_pending_stops()
    self.dlsps.delete_pipeline.assert_called_with(OLD_ID)
    self.assertEqual(self.instances[OLD_ID][0], PipelineState.ABORTED)
    self.assertFalse(PendingDLSPSStop.objects.exists())

  def test_exhausted_pending_stop_backs_off_and_recovers(self):
    self.instances[OLD_ID] = (QUEUED, '')
    entry = PendingDLSPSStop.objects.create(instance_id=OLD_ID)
    now = timezone.now()
    with patch('manager.pipeline_runtime.timezone.now', return_value=now):
      for _ in range(MAX_PENDING_STOP_ATTEMPTS):
        retry_pending_stops()
    entry.refresh_from_db()
    self.assertEqual(entry.attempts, MAX_PENDING_STOP_ATTEMPTS)
    self.assertEqual(entry.next_retry_at, now + pipeline_runtime.PENDING_STOP_RETRY_INTERVAL)
    self.dlsps.reset_mock()
    with patch('manager.pipeline_runtime.timezone.now',
               return_value=entry.next_retry_at - timedelta(microseconds=1)):
      retry_pending_stops()
    self.dlsps.get_pipeline_status.assert_not_called()
    self.assertTrue(PendingDLSPSStop.objects.filter(pk=entry.pk).exists())
    with patch('manager.pipeline_runtime.timezone.now', return_value=entry.next_retry_at):
      retry_pending_stops()
    entry.refresh_from_db()
    self.assertEqual(entry.attempts, MAX_PENDING_STOP_ATTEMPTS)
    self.assertEqual(entry.next_retry_at, now + 2 * pipeline_runtime.PENDING_STOP_RETRY_INTERVAL)
    self.instances[OLD_ID] = (RUNNING, '')
    self.dlsps.reset_mock()
    with patch('manager.pipeline_runtime.timezone.now', return_value=entry.next_retry_at):
      retry_pending_stops()
    self.dlsps.delete_pipeline.assert_called_once_with(OLD_ID)
    self.assertFalse(PendingDLSPSStop.objects.exists())

  def test_shutdown_retries_exhausted_stop_during_cooldown(self):
    entry = PendingDLSPSStop.objects.create(
      instance_id=OLD_ID, attempts=MAX_PENDING_STOP_ATTEMPTS,
      next_retry_at=timezone.now() + timedelta(minutes=5))
    self.instances[OLD_ID] = (RUNNING, '')
    stop_all_camera_instances()
    self.dlsps.delete_pipeline.assert_called_once_with(OLD_ID)
    self.assertFalse(PendingDLSPSStop.objects.filter(pk=entry.pk).exists())

  def test_failed_shutdown_preserves_exhausted_stop(self):
    entry = PendingDLSPSStop.objects.create(
      instance_id=OLD_ID, attempts=MAX_PENDING_STOP_ATTEMPTS,
      next_retry_at=timezone.now() + timedelta(minutes=5))
    self.instances[OLD_ID] = (QUEUED, '')
    with override_settings(DLSPS_STOP_TIMEOUT_S=0):
      stop_all_camera_instances()
    entry.refresh_from_db()
    self.assertEqual(entry.attempts, MAX_PENDING_STOP_ATTEMPTS)
    self.assertEqual(entry.last_error, 'stop not confirmed')
    self.assertIsNotNone(entry.next_retry_at)

  def test_launch_only_exhausted_stop_is_retained_and_retried(self):
    entry = PendingDLSPSStop.objects.create(launch_id=NEW_ID,
                                            attempts=MAX_PENDING_STOP_ATTEMPTS - 1)
    self.instances[OLD_ID] = (RUNNING, '')
    retry_pending_stops()
    entry.refresh_from_db()
    self.assertEqual((entry.instance_id, entry.launch_id, entry.attempts),
                     (None, NEW_ID, MAX_PENDING_STOP_ATTEMPTS))
    self.assertIsNotNone(entry.next_retry_at)
    self.launches[OLD_ID] = 'first ! fakesink' + launch_marker(NEW_ID)
    stop_all_camera_instances()
    self.dlsps.delete_pipeline.assert_called_once_with(OLD_ID)
    self.assertFalse(PendingDLSPSStop.objects.filter(pk=entry.pk).exists())

  def test_launch_only_pending_stop_records_resolved_instance(self):
    PendingDLSPSStop.objects.create(launch_id=NEW_ID)
    self.instances[OLD_ID] = (RUNNING, '')
    self.launches[OLD_ID] = 'first ! fakesink' + launch_marker(NEW_ID)
    self.state_after_stop = RUNNING
    retry_pending_stops()
    entry = PendingDLSPSStop.objects.get()
    self.assertEqual((entry.instance_id, entry.attempts), (OLD_ID, 1))
    self.dlsps.reset_mock()
    self.state_after_stop = PipelineState.ABORTED
    self.instances[OLD_ID] = (RUNNING, '')
    retry_pending_stops()
    self.dlsps.list_pipeline_statuses.assert_not_called()
    self.dlsps.delete_pipeline.assert_called_once_with(OLD_ID)
    self.assertFalse(PendingDLSPSStop.objects.exists())

  def test_launch_only_pending_stop_merges_into_entry_for_same_instance(self):
    PendingDLSPSStop.objects.create(instance_id=OLD_ID)
    PendingDLSPSStop.objects.create(launch_id=NEW_ID)
    self.instances[OLD_ID] = (RUNNING, '')
    self.launches[OLD_ID] = 'first ! fakesink' + launch_marker(NEW_ID)
    self.state_after_stop = RUNNING
    retry_pending_stops()
    self.assertEqual(list(PendingDLSPSStop.objects.values_list('instance_id', 'launch_id')),
                     [(OLD_ID, None)])

  def test_launch_only_pending_stop_is_kept_while_lookup_is_inconclusive(self):
    PendingDLSPSStop.objects.create(launch_id=NEW_ID)
    self.instances[OLD_ID] = (RUNNING, '')
    retry_pending_stops()
    entry = PendingDLSPSStop.objects.get()
    self.assertEqual((entry.instance_id, entry.attempts), (None, 1))
    self.dlsps.delete_pipeline.assert_not_called()

  def test_launch_only_pending_stop_is_kept_for_malformed_live_id(self):
    PendingDLSPSStop.objects.create(launch_id=NEW_ID)
    self.dlsps.list_pipeline_statuses.side_effect = None
    self.dlsps.list_pipeline_statuses.return_value = [pipeline_status('invalid-id', RUNNING)]
    with patch('manager.pipeline_runtime.log.warning') as warning:
      retry_pending_stops()
    entry = PendingDLSPSStop.objects.get()
    self.assertEqual((entry.instance_id, entry.launch_id, entry.attempts), (None, NEW_ID, 1))
    self.assertIn('invalid-id', warning.call_args.args[0])
    self.dlsps.get_pipeline.assert_not_called()
    self.dlsps.delete_pipeline.assert_not_called()
    self.dlsps.create_pipeline.assert_not_called()

  def test_pending_stop_finds_match_after_malformed_live_id_and_missing_metadata(self):
    PendingDLSPSStop.objects.create(launch_id=NEW_ID)
    self.instances[OLD_ID] = (RUNNING, '')
    target_id = uuid.uuid4()
    self.instances[target_id] = (RUNNING, '')
    self.launches[target_id] = 'first ! fakesink' + launch_marker(NEW_ID)
    self.dlsps.list_pipeline_statuses.side_effect = None
    self.dlsps.list_pipeline_statuses.return_value = [
      pipeline_status('invalid-id', RUNNING), pipeline_status(OLD_ID, RUNNING),
      pipeline_status('terminal-invalid', PipelineState.ABORTED),
      pipeline_status(target_id, RUNNING)]
    retry_pending_stops()
    self.dlsps.delete_pipeline.assert_called_once_with(target_id)
    self.assertFalse(PendingDLSPSStop.objects.exists())

  def test_pending_stop_finds_its_marker_after_missing_launch_metadata(self):
    PendingDLSPSStop.objects.create(launch_id=NEW_ID)
    self.instances[OLD_ID] = (RUNNING, '')
    target_id = uuid.uuid4()
    self.instances[target_id] = (RUNNING, '')
    self.launches[target_id] = 'first ! fakesink' + launch_marker(NEW_ID)
    retry_pending_stops()
    self.dlsps.delete_pipeline.assert_called_once_with(target_id)
    self.assertFalse(PendingDLSPSStop.objects.exists())

  def test_pending_stop_survives_unreachable_or_unconfigured_dlsps(self):
    self.dlsps.delete_pipeline.side_effect = DLSPSUnavailableError('down')
    for instance_id in (OLD_ID, NEW_ID):
      camera = self.make_camera(pipeline=self.first, instance_id=instance_id,
                                sensor_id=str(instance_id)[:20])
      with transaction.atomic():
        camera.delete()
      self.dlsps_cls.side_effect = ValueError('no url')
    self.assertEqual(set(PendingDLSPSStop.objects.values_list('instance_id', flat=True)),
                     {OLD_ID, NEW_ID})

  def test_sync_retries_pending_stops_without_pipeline_changes(self):
    self.instances[OLD_ID] = (RUNNING, '')
    PendingDLSPSStop.objects.create(instance_id=OLD_ID)
    self.set_vippet([], {})
    sync_vippet_pipelines()
    self.dlsps.delete_pipeline.assert_called_once_with(OLD_ID)
    self.assertFalse(PendingDLSPSStop.objects.exists())

  def test_sync_logs_deferred_reconciliation_warnings_without_callback(self):
    pipeline = Pipeline.objects.create(name='People (CPU)', pipeline='old',
                                       vippet_pipeline_id='people/cpu')
    self.make_camera(pipeline=pipeline, instance_id=OLD_ID)
    self.set_vippet([summary('people', 'People', 'cpu')], {('people', 'cpu'): 'new'})
    self.dlsps.create_pipeline.side_effect = DLSPSBadRequestError('invalid pipeline')
    with patch('manager.pipeline_runtime.log.warning') as warning:
      with transaction.atomic():
        result = sync_vippet_pipelines()
        self.assertEqual(result.warnings, [])
        self.dlsps.delete_pipeline.assert_not_called()
      warning.assert_called_once()
      self.assertIn('Deferred DLSPS reconciliation:', warning.call_args.args[0])
      self.assertIn('failed to start pipeline', warning.call_args.args[0])

  def test_sync_shows_reconciliation_warning_after_request_commit(self):
    pipeline = Pipeline.objects.create(name='People (CPU)', pipeline='old',
                                       vippet_pipeline_id='people/cpu')
    self.make_camera(pipeline=pipeline, instance_id=OLD_ID)
    self.set_vippet([summary('people', 'People', 'cpu')], {('people', 'cpu'): 'new'})
    self.dlsps.create_pipeline.side_effect = DLSPSBadRequestError('invalid pipeline')
    with patch.dict(connection.settings_dict, {'ATOMIC_REQUESTS': True}):
      response = self.rest.post('/api/v1/pipelines/sync', {}, format='json')
    self.assertEqual(response.status_code, 200, response.data)
    self.assertEqual(response.data['summary'],
                     'Synced with ViPPET: 0 created, 1 updated, 0 unchanged.')
    self.assertTrue(any('failed to start pipeline' in w for w in response.data['warnings']))
    self.dlsps.delete_pipeline.assert_called_once_with(OLD_ID)

  def test_rest_camera_id_change_rebinds_pipeline(self):
    publishing = Pipeline.objects.create(
      name='Publishing', pipeline='src ! sscape_post_inference_data_publish ! fakesink')
    camera = self.make_camera(pipeline=publishing, instance_id=OLD_ID, sensor_id='old-id')
    client = APIClient()
    client.force_authenticate(self.admin)
    response = client.put('/api/v1/camera/old-id', {'name': 'Runtime', 'sensor_id': 'new-id'},
                          format='json')
    self.assertEqual(response.status_code, 200, response.content)
    self.dlsps.delete_pipeline.assert_called_once_with(OLD_ID)
    self.assertEqual(self.started_pipelines(), ['src ! sscape_post_inference_data_publish cameraid="new-id" ! fakesink'])
    self.assertEqual(self.instance_id_of(camera), NEW_ID)

  def test_stop_all_camera_instances_resolves_unanswered_starts(self):
    self.dlsps.create_pipeline.side_effect = ['not-a-uuid']
    camera = self.make_camera(pipeline=self.first)
    reconcile_camera_pipeline(camera.pk)
    self.run_instance_of_launch(camera, OLD_ID)
    stop_all_camera_instances()
    self.dlsps.delete_pipeline.assert_called_once_with(OLD_ID)
    camera = Cam.objects.get(pk=camera.pk)
    self.assertEqual((camera.dlsps_instance_id, camera.dlsps_start_uncertain), (None, False))


class BindPipelineToCameraTests(SimpleTestCase):

  def test_quoted_element_name_is_left_alone(self):
    for pipeline in (
        'videotestsrc ! textoverlay text="sscape_post_inference_data_publish" ! fakesink',
        "videotestsrc ! textoverlay text='a sscape_post_inference_data_publish b' ! fakesink",
        'textoverlay text="x \\" sscape_post_inference_data_publish" ! fakesink',
        'textoverlay text="unterminated sscape_post_inference_data_publish ! fakesink'):
      with self.subTest(pipeline=pipeline):
        self.assertEqual(bind_pipeline_to_camera(pipeline, 'c1'), pipeline)

  def test_escapes_and_spaced_properties_are_tokenized(self):
    self.assertEqual(
      bind_pipeline_to_camera(
        'a ! sscape_post_inference_data_publish cameraid = "old" label=a\\ b ! fakesink', 'c1'),
      'a ! sscape_post_inference_data_publish label=a\\ b cameraid="c1" ! fakesink')

  def test_quoted_property_values_with_spaces_and_links_are_kept(self):
    self.assertEqual(
      bind_pipeline_to_camera(
        'a ! sscape_post_inference_data_publish label="a ! b c" cameraid="x y"'
        ' track-topic=t!fakesink', 'c1'),
      'a ! sscape_post_inference_data_publish label="a ! b c" track-topic=t cameraid="c1"'
      '!fakesink')

  def test_adds_cameraid_to_publish_element(self):
    self.assertEqual(
      bind_pipeline_to_camera('a ! sscape_post_inference_data_publish ! gvametapublish', 'c1'),
      'a ! sscape_post_inference_data_publish cameraid="c1" ! gvametapublish')

  def test_replaces_existing_cameraid_and_keeps_other_properties(self):
    self.assertEqual(
      bind_pipeline_to_camera(
        'a ! sscape_post_inference_data_publish cameraid="old cam" name=dp publish-image=true',
        'c1'),
      'a ! sscape_post_inference_data_publish name=dp publish-image=true cameraid="c1"')

  def test_escapes_quotes_in_sensor_id(self):
    self.assertEqual(bind_pipeline_to_camera('sscape_post_inference_data_publish', 'a"b'),
                     'sscape_post_inference_data_publish cameraid="a\\"b"')

  def test_leaves_pipelines_without_publish_element_unchanged(self):
    pipeline = ('src ! my_sscape_post_inference_data_publish ! '
                'sscape_post_inference_data_publish_x ! fakesink')
    self.assertEqual(bind_pipeline_to_camera(pipeline, 'c1'), pipeline)


class TagFilterParsingTests(SimpleTestCase):

  def test_blank_input_means_no_filter(self):
    for text in (None, '', '   ', ' , ,, '):
      with self.subTest(text=text):
        tag_filter = parse_tag_filter(text)
        self.assertEqual(tag_filter.labels, ())
        self.assertTrue(tag_filter.matches([]))
        self.assertTrue(tag_filter.matches(['Anything']))

  def test_tags_are_trimmed_and_deduplicated_ignoring_case(self):
    tag_filter = parse_tag_filter(' Scenescape , retail,SCENESCAPE,, Retail ', match_all=True)
    self.assertEqual(tag_filter.labels, ('Scenescape', 'retail'))
    self.assertTrue(tag_filter.match_all)
    self.assertEqual(tag_filter.describe(), 'tags all of: Scenescape, retail')

  def test_limits_are_enforced(self):
    self.assertEqual(len(parse_tag_filter(','.join(f't{i}' for i in range(MAX_FILTER_TAGS))).labels),
                     MAX_FILTER_TAGS)
    self.assertEqual(parse_tag_filter('x' * MAX_FILTER_TAG_LENGTH).labels, ('x' * MAX_FILTER_TAG_LENGTH,))
    invalid = (','.join(f't{i}' for i in range(MAX_FILTER_TAGS + 1)),
               'x' * (MAX_FILTER_TAG_LENGTH + 1), 'bad\ttag', 'bad\x00tag')
    for text in invalid:
      with self.subTest(text=text[:30]), self.assertRaises(ValueError):
        parse_tag_filter(text)

  def test_any_and_all_matching_ignore_case(self):
    any_filter = TagFilter(labels=('scenescape', 'Manufacturing'))
    all_filter = TagFilter(labels=('retail', 'SCENESCAPE'), match_all=True)
    cases = (
      (['Retail', 'Scenescape'], True, True),
      (['Retail'], False, False),
      (['Scenescape'], True, False),
      (['manufacturing'], True, False),
      ([], False, False),
      (['Retail Scenescape'], False, False),
    )
    for tags, any_expected, all_expected in cases:
      with self.subTest(tags=tags):
        self.assertEqual(any_filter.matches(tags), any_expected)
        self.assertEqual(all_filter.matches(tags), all_expected)


@override_settings(ENABLE_MLOPS_FLOW=True)
class ViPPETTagFilteredSyncTests(MockedClientsMixin, TransactionTestCase):

  def setUp(self):
    super().setUp()
    self.set_vippet(
      [summary('queuing', 'Queuing', 'cpu', 'gpu', tags=['Scenescape', 'Retail']),
       summary('parking', 'Parking', 'cpu', tags=['Smart Cities']),
       summary('shelf', 'Shelf', 'cpu', tags=['retail']),
       summary('untagged', 'Untagged', 'cpu')],
      {('queuing', 'cpu'): 'q-cpu', ('queuing', 'gpu'): 'q-gpu', ('parking', 'cpu'): 'p-cpu',
       ('shelf', 'cpu'): 's-cpu', ('untagged', 'cpu'): 'u-cpu'})

  def fetched_ids(self):
    return {call.args for call in self.vippet.get_pipeline_string.call_args_list}

  def test_any_filter_imports_only_matching_pipelines(self):
    result = sync_vippet_pipelines(parse_tag_filter('scenescape'))
    self.assertEqual(result.created, ['Queuing (CPU)', 'Queuing (GPU)'])
    self.assertEqual((result.pipelines_matched, result.pipelines_total), (1, 4))
    self.assertEqual(self.fetched_ids(), {('queuing', 'cpu'), ('queuing', 'gpu')})
    self.assertEqual(set(Pipeline.objects.values_list('vippet_pipeline_id', flat=True)),
                     {'queuing/cpu', 'queuing/gpu'})

  def test_any_filter_with_several_tags(self):
    result = sync_vippet_pipelines(parse_tag_filter('Retail, Smart Cities'))
    self.assertEqual(result.pipelines_matched, 3)
    self.assertEqual(sorted(result.created),
                     ['Parking (CPU)', 'Queuing (CPU)', 'Queuing (GPU)', 'Shelf (CPU)'])

  def test_all_filter_requires_every_tag(self):
    result = sync_vippet_pipelines(parse_tag_filter('RETAIL, scenescape', match_all=True))
    self.assertEqual(result.pipelines_matched, 1)
    self.assertEqual(result.created, ['Queuing (CPU)', 'Queuing (GPU)'])

  def test_no_filter_imports_everything(self):
    for tag_filter in (None, parse_tag_filter('')):
      with self.subTest(tag_filter=tag_filter):
        result = sync_vippet_pipelines(tag_filter)
        self.assertEqual(result.pipelines_matched, 4)
    self.assertEqual(Pipeline.objects.count(), 5)

  def test_no_match_imports_nothing(self):
    result = sync_vippet_pipelines(parse_tag_filter('Manufacturing'))
    self.assertEqual((result.created, result.pipelines_matched), ([], 0))
    self.vippet.get_pipeline_string.assert_not_called()

  def test_previously_imported_non_matching_variant_is_still_updated(self):
    parking = Pipeline.objects.create(name='Parking (CPU)', pipeline='old',
                                      vippet_pipeline_id='parking/cpu')
    camera = self.make_camera(pipeline=parking, instance_id=OLD_ID)
    result = sync_vippet_pipelines(parse_tag_filter('Scenescape'))
    self.assertEqual(sorted(result.updated + result.created),
                     ['Parking (CPU)', 'Queuing (CPU)', 'Queuing (GPU)'])
    self.assertEqual(result.updated, ['Parking (CPU)'])
    parking.refresh_from_db()
    self.assertEqual(parking.pipeline, 'p-cpu')
    self.dlsps.delete_pipeline.assert_called_once_with(OLD_ID)
    self.assertEqual(self.instance_id_of(camera), NEW_ID)
    self.assertNotIn(('shelf', 'cpu'), self.fetched_ids())


@override_settings(ENABLE_MLOPS_FLOW=True)
class PipelineSyncViewTagTests(MockedClientsMixin, TestCase):

  @classmethod
  def setUpTestData(cls):
    cls.admin = get_user_model().objects.create_user(
      username='tag-admin', is_staff=True, is_superuser=True)

  def setUp(self):
    super().setUp()
    self.client.force_login(self.admin)
    self.api = APIClient()
    self.api.force_authenticate(user=self.admin)
    self.url = '/api/v1/pipelines/sync'
    self.set_vippet(
      [summary('queuing', 'Queuing', 'cpu', tags=['Scenescape', 'Retail']),
       summary('parking', 'Parking', 'cpu', tags=['Smart Cities'])],
      {('queuing', 'cpu'): 'q-cpu', ('parking', 'cpu'): 'p-cpu'})

  def test_filter_is_applied_and_reported(self):
    response = self.api.post(self.url, {'tags': 'scenescape, Retail', 'tag_match': 'all'},
                             format='json')
    self.assertEqual(response.status_code, 200, response.data)
    self.assertEqual(
      response.data['summary'],
      'Synced with ViPPET (tags all of: scenescape, Retail): '
      '1 of 2 pipelines matched; 1 created, 0 updated, 0 unchanged.')
    self.assertEqual(list(Pipeline.objects.values_list('name', flat=True)), ['Queuing (CPU)'])

  def test_last_filter_is_remembered_in_session_for_api(self):
    from rest_framework.authtoken.models import Token
    # Session-authenticated client (how the React page stores the last filter).
    session_api = APIClient()
    session_api.force_login(self.admin)
    self.assertEqual(
      session_api.post(self.url, {'tags': 'Scenescape', 'tag_match': 'all'},
                       format='json').status_code, 200)
    token, _ = Token.objects.get_or_create(user=self.admin)
    # Same browser session + Token header (how the React page calls the API).
    data = session_api.get(
      '/api/v1/pipelines', HTTP_AUTHORIZATION=f'Token {token.key}')
    self.assertEqual(data.status_code, 200)
    self.assertEqual(data.json()['syncFilter'], {'tags': 'Scenescape', 'tagMatch': 'all'})
    other = APIClient()
    other.force_authenticate(user=self.admin)
    other_data = other.get('/api/v1/pipelines')
    self.assertEqual(other_data.data['syncFilter'], {'tags': '', 'tagMatch': 'any'})

  def test_default_api_sync_filter_is_empty_any(self):
    data = self.api.get('/api/v1/pipelines')
    self.assertEqual(data.status_code, 200)
    self.assertEqual(data.data['syncFilter'], {'tags': '', 'tagMatch': 'any'})

  def test_missing_fields_sync_everything(self):
    response = self.api.post(self.url, {}, format='json')
    self.assertEqual(response.status_code, 200, response.data)
    self.assertEqual(response.data['summary'],
                     'Synced with ViPPET: 2 created, 0 updated, 0 unchanged.')

  def test_invalid_filter_is_rejected_without_contacting_vippet(self):
    for data in ({'tags': 'x' * (MAX_FILTER_TAG_LENGTH + 1)}, {'tags': 'a', 'tag_match': 'some'},
                 {'tags': 'x' * 2001}):
      with self.subTest(data={k: v[:20] for k, v in data.items()}):
        response = self.api.post(self.url, data, format='json')
        self.assertEqual(response.status_code, 400)
    self.vippet_cls.assert_not_called()
    self.assertFalse(Pipeline.objects.exists())

  def test_filter_text_round_trips_in_json(self):
    response = self.api.post(self.url, {'tags': '<script>alert(1)</script>'}, format='json')
    self.assertEqual(response.status_code, 200, response.data)
    self.assertIn('<script>alert(1)</script>', response.data['summary'])
