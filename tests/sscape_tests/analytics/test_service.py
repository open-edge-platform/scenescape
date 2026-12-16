# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch
from pathlib import Path

import orjson
import numpy as np
import pytest

from analytics.adapters.scene_model import AnalyticsScene
from analytics.reid_identity import REID_DECISION_TOPIC, ReidIdentityMap
from analytics.service import AnalyticsService
from scene_common.mqtt import PubSub
from scene_common.schema import SchemaValidation
from scene_common.timestamp import get_epoch_time as _real_epoch_time, get_iso_time
from scene_common.transform import CameraPose


def _service(visibility_topic='regulated', rewrite_all_time=False, hierarchy=False):
  service = AnalyticsService.__new__(AnalyticsService)
  service.cert = None
  service.root_cert = None
  service.rewrite_all_time = rewrite_all_time
  service.regulate_cache = {}
  service.mqtt_auth = None
  service.reid_identities = ReidIdentityMap()
  service.schema_val = MagicMock()
  service.scene_data_schema_validator = None
  service.pubsub = MagicMock()
  service.cache_manager = MagicMock()
  service.visibility_topic = visibility_topic
  service.hierarchy = hierarchy
  return service


@pytest.mark.parametrize(('state', 'gid'), [
  ('pending_collection', 't1'),
  ('matched', 't1'),
  ('matched', 'gid-1'),
  ('query_no_match', 't1'),
  ('reid_disabled', 't1'),
])
def test_controller_reid_state_and_count_reach_regulated_output(state, gid):
  service = _service()
  scene = AnalyticsScene('Test scene', None)
  scene.uid = 'scene1'
  service.cache_manager.sceneWithID.return_value = scene
  decided_at = get_iso_time(99.0)
  similarity = 0.9 if state == 'matched' else None
  service.handleReidDecisionMessage(None, None, SimpleNamespace(payload=orjson.dumps({
    'scene_id': 'scene1', 'category': 'person', 'track_id': 't1', 'gid': gid,
    'matched': state == 'matched', 'reid_state': state, 'unique_id_count': 3,
    'similarity': similarity, 'decided_at': decided_at,
  })))
  message = SimpleNamespace(
    topic=PubSub.formatTopic(PubSub.DATA_SCENE, scene_id='scene1', thing_type='person'),
    payload=orjson.dumps({
      'id': 'scene1', 'name': 'Test scene', 'timestamp': get_iso_time(100.0),
      'unique_detection_count': 99,
      'objects': [{'id': 't1', 'category': 'person', 'translation': [1, 1, 0]}],
    }),
  )

  service.handleSceneDataMessage(None, None, message)

  topic, payload = service.pubsub.publish.call_args.args
  assert topic == PubSub.formatTopic(PubSub.DATA_REGULATED, scene_id='scene1')
  output = orjson.loads(payload)
  published_object = output['objects'][0]
  assert published_object['reid_state'] == state
  assert published_object['id'] == gid
  assert published_object['similarity'] == similarity
  if state == 'matched' and gid != 't1':
    assert published_object['previous_ids_chain'] == [{
      'id': 't1', 'timestamp': decided_at, 'similarity_score': similarity,
    }]
  else:
    assert 'previous_ids_chain' not in published_object
  assert output['unique_detection_count'] == 3


@pytest.mark.parametrize('frame_count', [0, 1])
def test_regulated_person_translation_follows_scene_updates(frame_count):
  service = _service()
  scene = AnalyticsScene('Test scene', None)
  scene.uid = 'scene1'
  service.cache_manager.sceneWithID.return_value = scene
  service.shouldPublish = MagicMock(return_value=True)
  for timestamp, translation in [(100.0, [1.0, 2.0, 0.0]),
                                 (101.0, [3.0, 4.0, 0.0])]:
    message = SimpleNamespace(
      topic=PubSub.formatTopic(PubSub.DATA_SCENE, scene_id='scene1', thing_type='person'),
      payload=orjson.dumps({
        'id': 'scene1', 'name': 'Test scene', 'timestamp': get_iso_time(timestamp),
        'objects': [{
          'id': 'person-1', 'category': 'person', 'type': 'person',
          'translation': translation, 'frame_count': frame_count,
        }],
      }),
    )

    service.handleSceneDataMessage(None, None, message)

    topic, payload = service.pubsub.publish.call_args.args
    assert topic == PubSub.formatTopic(PubSub.DATA_REGULATED, scene_id='scene1')
    assert orjson.loads(payload)['objects'][0]['translation'] == translation


@pytest.mark.parametrize("rotation", [[0, 0, 90], [0, 0, 2 ** 0.5, 2 ** 0.5]])
@pytest.mark.parametrize("invalid", [
  {'translation': [1, 2], 'rotation': [0, 0, 0]},
  {'translation': [1, 2, 3], 'rotation': [0, 0, 0, 0]},
  {'translation': [1, float('inf'), 3], 'rotation': [0, 0, 0]},
  {'translation': [1, 2, 3], 'rotation': [0, 0]},
  "invalid",
])
def test_regulated_output_uses_latest_dynamic_camera_pose(invalid, rotation):
  service = _service()
  service.calculateRate = MagicMock(return_value=10.0)
  service.shouldPublish = MagicMock(return_value=True)
  scene = AnalyticsScene('Test scene', None)
  scene.uid = 'scene1'
  scene.updateCameras([{
    'uid': 'handheld-01', 'resolution': [640, 480],
    'intrinsics': {'fx': 500, 'fy': 600, 'cx': 320, 'cy': 240},
    'translation': [0, 0, 3], 'rotation': [180, 0, 0], 'scale': [1, 1, 1],
  }])
  jdata = {
    'timestamp': get_iso_time(100.0),
    'id': 'scene1',
    'name': 'Test scene',
    'camera_id': 'handheld-01',
    'extrinsics': {
      'translation': [4.0, 5.0, 6.0],
      'rotation': rotation,
      'scale': [1.0, 1.0, 1.0],
    },
    'objects': [],
  }

  with patch('analytics.service.buildDetectionsList', return_value=[]), \
       patch('analytics.service.get_epoch_time', return_value=100.0):
    service.publishRegulatedDetections(scene, [], 'person', jdata, 'handheld-01')

  payload = orjson.loads(service.pubsub.publish.call_args.args[1])
  assert payload['cameras'][0]['id'] == 'handheld-01'
  assert payload['cameras'][0]['pose_provenance']['class'] == 'live'
  assert payload['cameras'][0]['pose_provenance']['origin'] == 'detector.extrinsics'
  assert payload['cameras'][0]['dynamic_pose'] is True
  assert payload['cameras'][0]['translation'] == [4.0, 5.0, 6.0]
  assert payload['cameras'][0]['rotation'] == pytest.approx([0, 0, 0.5 ** 0.5, 0.5 ** 0.5])
  jdata['extrinsics'] = invalid
  with patch('analytics.service.buildDetectionsList', return_value=[]):
    service.publishRegulatedDetections(scene, [], 'person', jdata, 'handheld-01')
  assert orjson.loads(service.pubsub.publish.call_args.args[1])['cameras'] == payload['cameras']
  assert set(service.regulate_cache['scene1']) == {'objects', 'rate', 'last'}


def test_configured_camera_state_publishes_quaternion():
  state = AnalyticsService._camera_state(_mobile_scene().cameras['mobile'])
  assert state['rotation'] == pytest.approx([1, 0, 0, 0])
  assert state['translation'] == [0, 0, 3]
  assert state['pose_locked'] is False
  assert state['pose_provenance']['class'] == 'calibration'
  assert state['pose_provenance']['origin'] == 'unknown'
  assert state['dynamic_pose'] is False


def test_configured_policy_ignores_observation_and_publishes_static_provenance():
  scene = _mobile_scene()
  scene.cameras['mobile'].pose_locked = True
  original = scene.cameras['mobile']
  observation = _service()._prepare_observation_scene(scene, {
    'camera_id': 'mobile',
    'extrinsics': {'translation': [10, 20, 3], 'rotation': [0, 0, 0, 1]},
  }, None)
  assert observation.cameras['mobile'] is original
  state = AnalyticsService._camera_state(original)
  assert state['pose_locked'] is True
  assert state['pose_provenance']['class'] == 'calibration'
  assert state['dynamic_pose'] is False
  assert state['translation'] == [0, 0, 3]


def test_dynamic_pose_alias_matches_provenance_class_even_when_locked():
  scene = _mobile_scene()
  camera = scene.cameras['mobile']
  camera.pose_locked = True
  camera.pose_provenance = {
    'class': 'live', 'origin': 'detector.extrinsics',
  }
  state = AnalyticsService._camera_state(camera)
  assert state['pose_locked'] is True
  assert state['pose_provenance']['class'] == 'live'
  assert state['dynamic_pose'] is True


@pytest.mark.parametrize('bad_provenance', [None, 'live', {}, {'origin': 'manager.rest'}])
def test_camera_state_falls_back_when_pose_provenance_missing(bad_provenance):
  scene = _mobile_scene()
  camera = scene.cameras['mobile']
  camera.pose_provenance = bad_provenance
  state = AnalyticsService._camera_state(camera)
  assert state['pose_provenance'] == {
    'class': 'calibration', 'origin': 'unknown',
  }
  assert state['dynamic_pose'] is False


def test_camera_state_ignores_stale_pose_source_when_publishing_provenance():
  scene = _mobile_scene()
  camera = scene.cameras['mobile']
  camera.pose_source = 'observation'
  camera.pose_provenance = {
    'class': 'calibration', 'origin': 'manager.rest',
  }
  state = AnalyticsService._camera_state(camera)
  assert state['pose_provenance']['class'] == 'calibration'
  assert state['dynamic_pose'] is False


def test_projection_scene_uses_dynamic_pose_without_mutating_configured_camera():
  from scene_common.camera import Camera
  configured = Camera('mobile', {
    'intrinsics': {'fx': 500, 'fy': 600, 'cx': 320, 'cy': 240},
    'translation': [0, 0, 2], 'rotation': [45, 0, 0], 'scale': [1, 1, 1],
  }, resolution=[640, 480])
  scene = AnalyticsScene('projection-test', None)
  scene.uid = 'scene1'
  scene.cameras = {'mobile': configured}
  observation = _service()._prepare_observation_scene(scene, {
    'camera_id': 'mobile',
    'extrinsics': {'translation': [10, 20, 3], 'rotation': [45, 0, 90], 'scale': [1, 1, 1]},
  }, None)
  assert observation is not scene
  assert not hasattr(scene.cameraWithID('mobile'), 'configured_pose')
  assert observation.cameraWithID('mobile') is scene.cameraWithID('mobile')
  assert observation.cameraWithID('mobile') is not configured
  assert observation.cameraWithID('mobile').pose.translation.asNumpyCartesian == pytest.approx([10, 20, 3])
  assert configured.pose.translation.asNumpyCartesian == pytest.approx([0, 0, 2])


def _mobile_scene():
  from scene_common.camera import Camera
  scene = AnalyticsScene('mobile-test', None)
  scene.uid = 'scene1'
  scene.cameras = {'mobile': Camera('mobile', {
    'intrinsics': {'fx': 500, 'fy': 600, 'cx': 320, 'cy': 240},
    'translation': [0, 0, 3], 'rotation': [180, 0, 0], 'scale': [1, 1, 1],
  }, resolution=[640, 480])}
  return scene


@pytest.mark.parametrize("visibility", [None, [], ['mobile']])
def test_visibility_and_events_use_current_or_cached_dynamic_pose(visibility):
  from scene_common.geometry import Point
  service = _service()
  service.shouldPublish = MagicMock(return_value=True)
  scene = _mobile_scene()
  configured = scene.cameras['mobile']
  assert configured.pose.regionOfView.isPointWithin(Point(0, 0, 0))
  service.cache_manager.sceneWithID.return_value = scene
  scene._updateEvents = MagicMock()
  obj = {'id': 'person-1', 'category': 'person', 'translation': [0, 0, 0], 'size': [1, 1, 2]}
  if visibility is not None:
    obj['visibility'] = visibility
  for index, extrinsics in enumerate([
    {'translation': [1000, 0, 3], 'rotation': [180, 0, 0]},
    None,
    {'translation': [1], 'rotation': [180, 0, 0]},
  ]):
    payload = {'id': 'scene1', 'name': scene.name, 'timestamp': get_iso_time(100 + index),
               'camera_id': 'mobile', 'objects': [obj]}
    if extrinsics is not None:
      payload['extrinsics'] = extrinsics
    service.handleSceneDataMessage(None, None, SimpleNamespace(
      topic=PubSub.formatTopic(PubSub.DATA_SCENE, scene_id='scene1', thing_type='person'),
      payload=orjson.dumps(payload),
    ))
    expected = visibility or []
    assert scene._updateEvents.call_args.args[2][0].visibility == expected
    output = orjson.loads(service.pubsub.publish.call_args.args[1])
    assert output['objects'][0]['visibility'] == expected
    assert output['cameras'][0]['translation'] == [1000, 0, 3]
    assert configured.pose.translation.asNumpyCartesian == pytest.approx([0, 0, 3])


def test_dynamic_pose_reprojects_other_categories_and_empty_category_frames():
  from scene_common.detections_builder import computeCameraBounds
  service = _service()
  service.shouldPublish = MagicMock(return_value=True)
  scene = _mobile_scene()
  scene._updateEvents = MagicMock()
  service.cache_manager.sceneWithID.return_value = scene

  def frame(category, x, objects):
    service.handleSceneDataMessage(None, None, SimpleNamespace(
      topic=PubSub.formatTopic(PubSub.DATA_SCENE, scene_id='scene1', thing_type=category),
      payload=orjson.dumps({
        'id': 'scene1', 'name': scene.name, 'timestamp': get_iso_time(100 + x),
        'camera_id': 'mobile',
        'extrinsics': {'translation': [x, 0, 3], 'rotation': [180, 0, 0]},
        'objects': objects,
      }),
    ))
    return orjson.loads(service.pubsub.publish.call_args.args[1])

  person = {'id': 'p1', 'category': 'person', 'translation': [2.5, 0, 0],
            'size': [0.5, 0.5, 1.7]}
  vehicle = {'id': 'v1', 'category': 'vehicle', 'translation': [0.5, 0, 0],
             'size': [1, 1, 1], 'visibility': ['mobile']}
  first = frame('person', 0, [person])
  first_person = next(obj for obj in first['objects'] if obj['id'] == 'p1')
  assert first_person['visibility'] == []
  with patch('analytics.service.computeCameraBounds', wraps=computeCameraBounds) as bounds:
    second = frame('vehicle', 2.5, [vehicle])
  assert {call.args[1].category for call in bounds.call_args_list} == {'person', 'vehicle'}
  for call in bounds.call_args_list:
    assert call.args[0].cameras['mobile'].pose.translation.x == pytest.approx(2.5)
  p1 = next(obj for obj in second['objects'] if obj['id'] == 'p1')
  assert p1['visibility'] == ['mobile']
  assert p1['camera_bounds']
  third = frame('vehicle', 2.7, [])
  assert [obj['id'] for obj in third['objects']] == ['p1']
  assert third['objects'][0]['camera_bounds'] != p1['camera_bounds']
  assert scene.cameras['mobile'].pose.translation.x == pytest.approx(2.7)
  assert scene.cameras['mobile'].pose_source == 'observation'


def test_camera_publication_uses_projection_snapshot_during_configuration_refresh():
  service = _service()
  service.shouldPublish = MagicMock(return_value=True)
  scene = _mobile_scene()
  message = {
    'id': scene.uid, 'name': scene.name, 'timestamp': get_iso_time(100),
    'camera_id': 'mobile',
    'extrinsics': {'translation': [10, 20, 3], 'rotation': [180, 0, 0]},
  }

  def refresh_during_projection(objects, snapshot, *args, **kwargs):
    scene.updateCameras([{
      'uid': 'mobile', 'resolution': [1280, 960],
      'intrinsics': {'fx': 900, 'fy': 1000, 'cx': 640, 'cy': 480},
      'translation': [5, 6, 7], 'rotation': [0, 0, 0], 'scale': [1, 1, 1],
    }])
    assert scene.cameras['mobile'].pose.translation.asNumpyCartesian == pytest.approx([10, 20, 3])
    # Unlocked live observation keeps prior optics (not config fx=900).
    assert scene.cameras['mobile'].pose.intrinsics.intrinsics[0, 0] == pytest.approx(500)
    assert snapshot.cameras['mobile'].pose.intrinsics.intrinsics[0, 0] == pytest.approx(500)
    scene.updateCameraPose('mobile', {'translation': [30, 40, 3], 'rotation': [180, 0, 0]})
    assert snapshot.cameras['mobile'].pose.translation.asNumpyCartesian == pytest.approx([10, 20, 3])
    return []

  with patch('analytics.service.buildDetectionsList', side_effect=refresh_during_projection):
    service.publishRegulatedDetections(scene, [], 'person', message, None)
  payload = orjson.loads(service.pubsub.publish.call_args.args[1])
  assert payload['cameras'][0]['translation'] == [10, 20, 3]
  assert payload['cameras'][0]['pose_provenance']['class'] == 'live'
  assert payload['cameras'][0]['pose_provenance']['origin'] == 'detector.extrinsics'
  assert payload['cameras'][0]['dynamic_pose'] is True
  message.pop('extrinsics')
  service.publishRegulatedDetections(scene, [], 'person', message, None)
  payload = orjson.loads(service.pubsub.publish.call_args.args[1])
  assert payload['cameras'][0]['translation'] == [30, 40, 3]


def test_delayed_reid_match_preserves_region_dwell_and_crossing(make_region, make_tripwire):
  service = _service()
  scene = AnalyticsScene('Test scene', None)
  scene.uid = 'scene1'
  scene.regions = {'region-1': make_region()}
  scene.tripwires = {'tripwire-1': make_tripwire(points=[[5, 0], [5, 10]])}
  service.cache_manager.sceneWithID.return_value = scene
  service.publishDetections = MagicMock()

  def frame(when, position):
    scene.events = {}
    scene.analytics_state.region('region-1').clear_frame_state()
    message = SimpleNamespace(
      topic=PubSub.formatTopic(PubSub.DATA_SCENE, scene_id='scene1', thing_type='person'),
      payload=orjson.dumps({
        'timestamp': get_iso_time(when),
        'objects': [{'id': 'track-1', 'category': 'person', 'translation': position}],
      }),
    )
    with patch('analytics.adapters.scene_model.publish_events'):
      service.handleSceneDataMessage(None, None, message)

  for when in range(100, 105):
    frame(when, [4, 5, 0])
  original = scene.getTrackedObjects('person')[0]
  chain = original.chain_data
  history = scene.object_history_cache['track-1']
  entered = chain.regions['region-1']['entered']
  region_object = scene.analytics_state.region('region-1').objects['person'][0]
  service.handleReidDecisionMessage(None, None, SimpleNamespace(payload=orjson.dumps({
    'scene_id': 'scene1', 'category': 'person', 'track_id': 'track-1',
    'gid': 'gid-1', 'matched': True, 'similarity': 0.9,
  })))

  frame(105, [6, 5, 0])

  assert scene.getTrackedObjects('person') == [original]
  assert original.gid == 'gid-1'
  assert original.chain_data is chain
  assert scene.object_history_cache['gid-1'] is history
  assert 'track-1' not in scene.object_history_cache
  assert 'track-1' not in scene._analytics_objects
  assert chain.regions['region-1']['entered'] == entered
  assert len(chain.publishedLocations) == 6
  assert region_object.gid == 'gid-1'
  assert scene.analytics_state.region('region-1').entered == {}
  assert scene.analytics_state.region('region-1').exited == {}
  assert all(key != 'region-1' for key, _ in scene.events.get('objects', []))
  crossing = scene.analytics_state.tripwire('tripwire-1').objects['person']
  assert crossing[0].object.gid == 'gid-1'

  frame(106, [6, 5, 0])
  assert scene.getTrackedObjects('person')[0] is original
  assert chain.regions['region-1']['entered'] == entered
  assert len(chain.publishedLocations) == 7
  assert all(key != 'region-1' for key, _ in scene.events.get('objects', []))

  frame(110, [11, 5, 0])

  exited = scene.analytics_state.region('region-1').exited['person']
  assert len(exited) == 1
  assert exited[0][0].gid == 'gid-1'
  assert exited[0][1] == 7.0


@pytest.mark.parametrize('category', ['person', 'vehicle'])
def test_reid_rename_does_not_overwrite_live_identity(category):
  scene = AnalyticsScene('Test scene', None)
  scene.updateTrackedObjects('person', [
    {'id': 'track-1', 'category': 'person', 'translation': [1, 1, 0]},
    {'id': 'gid-1', 'category': category, 'translation': [2, 2, 0]},
  ])
  original = scene._analytics_objects['track-1']
  existing = scene._analytics_objects['gid-1']
  history = scene.object_history_cache.copy()
  identities = ReidIdentityMap()
  identities.update({
    'scene_id': 'scene1', 'category': 'person', 'track_id': 'track-1',
    'gid': 'gid-1', 'matched': True,
  })
  objects = [{'id': 'track-1', 'category': 'person'}]

  assert identities.apply('scene1', 'person', objects,
                          rename_object=scene.updateTrackedObjectId) == 0

  assert objects == [{'id': 'track-1', 'category': 'person'}]
  assert scene._analytics_objects['track-1'] is original
  assert original.gid == 'track-1'
  assert scene._analytics_objects['gid-1'] is existing
  assert scene.object_history_cache['track-1'] is history['track-1']
  assert scene.object_history_cache['gid-1'] is history['gid-1']


class TestInit:

  def test_init_wires_collaborators(self):
    with patch('analytics.service.SchemaValidation') as mock_schema, \
         patch('analytics.service.PubSub') as mock_pubsub_cls, \
         patch('analytics.service.CacheManager') as mock_cache_cls:
      mock_pubsub_instance = MagicMock()
      mock_pubsub_cls.return_value = mock_pubsub_instance

      service = AnalyticsService(
        rewrite_all_time=False, mqtt_broker='broker', mqtt_auth='auth',
        rest_url='rest', rest_auth='rest-auth', client_cert='cert',
        root_cert='root', schema_file='schema.json',
        visibility_topic='regulated', data_source='rest',
      )

    mock_schema.assert_called_once_with('schema.json', is_multi_message=True)
    mock_pubsub_cls.assert_called_once_with('auth', 'cert', 'root', 'broker', keepalive=60)
    assert mock_pubsub_instance.onConnect == service.onConnect
    mock_pubsub_instance.connect.assert_called_once()
    mock_cache_cls.assert_called_once()
    assert service.visibility_topic == 'regulated'
    assert service.scene_data_schema_validator is None

  def test_init_loads_scene_data_schema_when_file_exists(self):
    with patch('analytics.service.SchemaValidation') as mock_schema, \
         patch('analytics.service.PubSub'), \
         patch('analytics.service.CacheManager'), \
         patch('analytics.service.Path') as mock_path_cls:
      mock_path_cls.return_value.exists.return_value = True
      meta_validator = MagicMock(name='meta')
      scene_validator = MagicMock(name='scene')
      mock_schema.side_effect = [meta_validator, scene_validator]

      service = AnalyticsService(
        rewrite_all_time=False, mqtt_broker='broker', mqtt_auth='auth',
        rest_url='rest', rest_auth='rest-auth', client_cert='cert',
        root_cert='root', schema_file='schema.json',
        visibility_topic='regulated', data_source='rest',
        scene_data_schema_file='scene-data.schema.json',
      )

    assert mock_schema.call_count == 2
    mock_schema.assert_any_call('scene-data.schema.json', is_multi_message=False)
    assert service.scene_data_schema_validator is scene_validator


class TestShouldPublish:

  def test_true_when_last_is_none(self):
    service = _service()
    assert service.shouldPublish(None, 100.0, 1.0) is True

  def test_true_when_delay_elapsed(self):
    service = _service()
    assert service.shouldPublish(10.0, 11.0, 1.0) is True

  def test_false_when_within_delay(self):
    service = _service()
    assert service.shouldPublish(10.0, 10.5, 1.0) is False


class TestCalculateRate:

  def test_first_call_initialises_rate(self):
    service = _service()
    with patch('analytics.service.get_epoch_time', return_value=100.0):
      rate = service.calculateRate()

    assert service.regulate_last == 100.0
    assert rate == pytest.approx(100 / 101)

  def test_second_call_uses_running_average(self):
    service = _service()
    with patch('analytics.service.get_epoch_time', return_value=100.0):
      first_rate = service.calculateRate()
    with patch('analytics.service.get_epoch_time', return_value=105.0):
      second_rate = service.calculateRate()

    expected = (first_rate * 100 + 5.0) / 101
    assert second_rate == pytest.approx(expected)
    assert service.regulate_last == 105.0


class TestPublishDetections:

  def test_initialises_scene_attrs_and_delegates(self):
    service = _service()
    scene = SimpleNamespace(uid='scene1')
    service.publishRegulatedDetections = MagicMock()
    service.publishRegionDetections = MagicMock()

    service.publishDetections(scene, ['obj'], 10.0, 'person', {'id': 'x'}, 'cam1')

    assert scene.lastPubCount == {}
    assert scene.last_published_detection['anything'] is None
    service.publishRegulatedDetections.assert_called_once_with(
      scene, ['obj'], 'person', {'id': 'x'}, 'cam1', None)
    service.publishRegionDetections.assert_called_once_with(
      scene, ['obj'], 'person', {'id': 'x'})

  def test_does_not_reinitialise_existing_attrs(self):
    service = _service()
    scene = SimpleNamespace(uid='scene1', lastPubCount={'existing': 1})
    service.publishRegulatedDetections = MagicMock()
    service.publishRegionDetections = MagicMock()

    service.publishDetections(scene, [], 10.0, 'person', {}, None)

    assert scene.lastPubCount == {'existing': 1}


class TestPublishRegulatedDetections:

  def _scene_obj(self, uid='scene1', cameras=None, regulated_rate=30):
    scene = AnalyticsScene('Test scene', None)
    scene.uid = uid
    scene.cameras = cameras or {}
    scene.regulated_rate = regulated_rate
    return scene

  def test_first_publish_sends_message_and_records_last(self):
    service = _service()
    scene_obj = self._scene_obj()
    jdata = {'timestamp': 'ts', 'id': 'scene1', 'name': 'Scene 1'}

    with patch('analytics.service.buildDetectionsList', return_value=[{'id': 'obj-1'}]), \
         patch('analytics.service.computeCameraBounds'), \
         patch('analytics.service.get_epoch_time', return_value=100.0):
      service.publishRegulatedDetections(scene_obj, [SimpleNamespace(gid='obj-1')], 'person', jdata, None)

    service.pubsub.publish.assert_called_once()
    topic_arg, payload_arg = service.pubsub.publish.call_args.args
    assert topic_arg == PubSub.formatTopic(PubSub.DATA_REGULATED, scene_id='scene1')
    published = orjson.loads(payload_arg)
    assert published['objects'] == [{'id': 'obj-1'}]
    assert service.regulate_cache['scene1']['last'] == 100.0

  def test_second_call_within_rate_interval_does_not_republish(self):
    service = _service()
    scene_obj = self._scene_obj(regulated_rate=1)  # 1 second interval
    jdata = {'timestamp': 'ts', 'id': 'scene1', 'name': 'Scene 1'}

    with patch('analytics.service.buildDetectionsList', return_value=[]), \
         patch('analytics.service.get_epoch_time', return_value=100.0):
      service.publishRegulatedDetections(scene_obj, [], 'person', jdata, None)
    with patch('analytics.service.buildDetectionsList', return_value=[]), \
         patch('analytics.service.get_epoch_time', return_value=100.1):
      service.publishRegulatedDetections(scene_obj, [], 'person', jdata, None)

    assert service.pubsub.publish.call_count == 1

  def test_regulated_topic_computes_camera_bounds_for_matching_objects(self):
    service = _service(visibility_topic='regulated')
    scene_obj = self._scene_obj()
    msg_obj = SimpleNamespace(gid='obj-1')
    jdata = {'timestamp': 'ts', 'id': 'scene1', 'name': 'Scene 1'}

    with patch('analytics.service.buildDetectionsList', return_value=[{'id': 'obj-1'}]), \
         patch('analytics.service.computeCameraBounds') as mock_bounds, \
         patch('analytics.service.get_epoch_time', return_value=100.0):
      service.publishRegulatedDetections(scene_obj, [msg_obj], 'person', jdata, None)

    mock_bounds.assert_called_once()
    snapshot, projected_object, detection = mock_bounds.call_args.args
    assert snapshot is not scene_obj
    assert snapshot.cameras == scene_obj.cameras
    assert projected_object is msg_obj
    assert detection == {'id': 'obj-1'}

  def test_unregulated_topic_does_not_compute_camera_bounds(self):
    service = _service(visibility_topic='unregulated')
    scene_obj = self._scene_obj()
    msg_obj = SimpleNamespace(gid='obj-1')
    jdata = {'timestamp': 'ts', 'id': 'scene1', 'name': 'Scene 1'}

    with patch('analytics.service.buildDetectionsList', return_value=[{'id': 'obj-1'}]), \
         patch('analytics.service.computeCameraBounds') as mock_bounds, \
         patch('analytics.service.get_epoch_time', return_value=100.0):
      service.publishRegulatedDetections(scene_obj, [msg_obj], 'person', jdata, None)

    mock_bounds.assert_not_called()

  def test_none_topic_does_not_compute_camera_bounds(self):
    service = _service(visibility_topic='none')
    scene_obj = self._scene_obj()
    msg_obj = SimpleNamespace(gid='obj-1')
    jdata = {'timestamp': 'ts', 'id': 'scene1', 'name': 'Scene 1'}

    with patch('analytics.service.buildDetectionsList', return_value=[{'id': 'obj-1'}]), \
         patch('analytics.service.computeCameraBounds') as mock_bounds, \
         patch('analytics.service.get_epoch_time', return_value=100.0):
      service.publishRegulatedDetections(scene_obj, [msg_obj], 'person', jdata, None)

    mock_bounds.assert_not_called()

  def test_camera_rate_recorded_when_camera_configured(self):
    service = _service()
    scene_obj = self._scene_obj(cameras={'cam1': object()})
    jdata = {
      'timestamp': 'ts', 'id': 'scene1', 'name': 'Scene 1', 'rate': 12.5,
      'objects': [{'visibility': ['cam1', 'cam-unknown']}],
    }

    with patch('analytics.service.buildDetectionsList', return_value=[]), \
         patch('analytics.service.get_epoch_time', return_value=100.0):
      service.publishRegulatedDetections(scene_obj, [], 'person', jdata, None)

    assert service.regulate_cache['scene1']['rate'] == {'cam1': 12.5}


class TestPublishRegionDetections:

  def test_publishes_when_objects_present_in_region(self):
    service = _service()
    scene = SimpleNamespace(uid='scene1', name='SceneA', regions={'roi': object()},
                             lastPubCount={})
    obj = SimpleNamespace(chain_data=SimpleNamespace(regions={'roi': {'entered': 't'}}))
    jdata = {'timestamp': '2026-01-01T00:00:00.000Z'}

    with patch('analytics.service.buildDetectionsList', return_value=[{'id': 'obj-1'}]), \
         patch('analytics.service.get_epoch_time', return_value=100.0):
      service.publishRegionDetections(scene, [obj], 'person', jdata)

    service.pubsub.publish.assert_called_once()
    assert scene.lastPubCount['SceneA/roi/person'] == 1

  def test_publishes_baseline_zero_when_region_never_published_before(self):
    """First observation of a region (even with no objects) is published once
    to establish the baseline of zero occupancy."""
    service = _service()
    scene = SimpleNamespace(uid='scene1', name='SceneA', regions={'roi': object()},
                             lastPubCount={})
    jdata = {'timestamp': '2026-01-01T00:00:00.000Z'}

    with patch('analytics.service.buildDetectionsList', return_value=[]), \
         patch('analytics.service.get_epoch_time', return_value=100.0):
      service.publishRegionDetections(scene, [], 'person', jdata)

    service.pubsub.publish.assert_called_once()
    assert scene.lastPubCount['SceneA/roi/person'] == 0

  def test_publishes_transition_to_empty_once(self):
    service = _service()
    scene = SimpleNamespace(uid='scene1', name='SceneA', regions={'roi': object()},
                             lastPubCount={'SceneA/roi/person': 1})
    jdata = {'timestamp': '2026-01-01T00:00:00.000Z'}

    with patch('analytics.service.buildDetectionsList', return_value=[]), \
         patch('analytics.service.get_epoch_time', return_value=100.0):
      service.publishRegionDetections(scene, [], 'person', jdata)

    service.pubsub.publish.assert_called_once()
    assert scene.lastPubCount['SceneA/roi/person'] == 0

  def test_no_further_publish_after_transition_to_empty(self):
    service = _service()
    scene = SimpleNamespace(uid='scene1', name='SceneA', regions={'roi': object()},
                             lastPubCount={'SceneA/roi/person': 0})
    jdata = {'timestamp': '2026-01-01T00:00:00.000Z'}

    with patch('analytics.service.buildDetectionsList', return_value=[]), \
         patch('analytics.service.get_epoch_time', return_value=100.0):
      service.publishRegionDetections(scene, [], 'person', jdata)

    service.pubsub.publish.assert_not_called()


class TestHandleSceneDataMessage:

  def _message(self, scene_id='scene1', thing_type='person', objects=None, timestamp='2026-01-01T00:00:00.000Z'):
    payload = orjson.dumps({'objects': objects or [], 'timestamp': timestamp})
    return SimpleNamespace(topic=f'scenescape/data/scene/{scene_id}/{thing_type}', payload=payload)

  def test_unknown_scene_returns_early(self):
    service = _service()
    service.cache_manager.sceneWithID.return_value = None
    message = self._message()

    service.handleSceneDataMessage(None, None, message)

    service.cache_manager.sceneWithID.assert_called_once_with('scene1')

  def test_invalid_json_returns_early(self):
    service = _service()
    message = SimpleNamespace(
      topic='scenescape/data/scene/scene1/person',
      payload=b'not-json',
    )

    service.handleSceneDataMessage(None, None, message)

    service.cache_manager.sceneWithID.assert_not_called()

  def test_invalid_utf8_returns_early(self):
    service = _service()
    message = SimpleNamespace(
      topic='scenescape/data/scene/scene1/person',
      payload=b'\xff\xfe',
    )

    service.handleSceneDataMessage(None, None, message)

    service.cache_manager.sceneWithID.assert_not_called()

  def test_invalid_scene_data_schema_returns_early(self):
    service = _service()
    service.scene_data_schema_validator = MagicMock()
    service.scene_data_schema_validator.validate.return_value = False
    scene = MagicMock()
    service.cache_manager.sceneWithID.return_value = scene
    service.publishDetections = MagicMock()
    message = self._message()

    service.handleSceneDataMessage(None, None, message)

    service.scene_data_schema_validator.validate.assert_called_once()
    scene.updateTrackedObjects.assert_not_called()
    scene._updateVisible.assert_not_called()
    scene._updateEvents.assert_not_called()
    service.publishDetections.assert_not_called()

  def test_known_scene_processes_and_publishes(self):
    service = _service()
    scene = MagicMock()
    scene.getTrackedObjects.return_value = ['analytics-obj']
    service.cache_manager.sceneWithID.return_value = scene
    service.publishDetections = MagicMock()
    message = self._message()

    service.handleSceneDataMessage(None, None, message)

    scene.updateTrackedObjects.assert_called_once_with('person', [])
    scene.getTrackedObjects.assert_called_once_with('person')
    scene.cameraSnapshot.return_value._updateVisible.assert_called_once_with(
      scene.getAllTrackedObjects.return_value)
    scene._updateEvents.assert_called_once()
    method_names = [name for name, _, _ in scene.mock_calls]
    assert method_names.index('cameraSnapshot()._updateVisible') < method_names.index('_updateEvents')
    args, kwargs = scene._updateEvents.call_args
    assert args[0] == 'person'
    assert args[2] == ['analytics-obj']
    assert kwargs['publish_fn'] == service.pubsub.publish
    service.publishDetections.assert_called_once()


class TestHandleSensorMessage:

  def _message(self, payload_dict):
    return SimpleNamespace(
      topic='scenescape/data/sensor/sensor1',
      payload=orjson.dumps(payload_dict),
    )

  def test_invalid_json_returns_early(self):
    service = _service()
    message = SimpleNamespace(
      topic='scenescape/data/sensor/sensor1',
      payload=b'not-json',
    )

    service.handleSensorMessage(None, None, message)

    service.schema_val.validateMessage.assert_not_called()
    service.cache_manager.sceneWithSensorID.assert_not_called()

  def test_invalid_utf8_returns_early(self):
    service = _service()
    message = SimpleNamespace(
      topic='scenescape/data/sensor/sensor1',
      payload=b'\xff\xfe',
    )

    service.handleSensorMessage(None, None, message)

    service.schema_val.validateMessage.assert_not_called()
    service.cache_manager.sceneWithSensorID.assert_not_called()

  def test_invalid_schema_returns_early(self):
    service = _service()
    service.schema_val.validateMessage.return_value = False
    message = self._message({'id': 'sensor1', 'value': 1, 'timestamp': '2026-01-01T00:00:00.000Z'})

    service.handleSensorMessage(None, None, message)

    service.cache_manager.sceneWithSensorID.assert_not_called()

  def test_unknown_scene_returns_early(self):
    service = _service()
    service.schema_val.validateMessage.return_value = True
    service.cache_manager.sceneWithSensorID.return_value = None
    message = self._message({'id': 'sensor1', 'value': 1, 'timestamp': '2026-01-01T00:00:00.000Z'})

    service.handleSensorMessage(None, None, message)

  def test_processing_failure_invalidates_cache(self):
    service = _service()
    service.schema_val.validateMessage.return_value = True
    scene = MagicMock()
    scene.processSensorData.return_value = False
    service.cache_manager.sceneWithSensorID.return_value = scene
    message = self._message({'id': 'sensor1', 'value': 1, 'timestamp': '2026-01-01T00:00:00.000Z'})

    with patch('analytics.service.publish_events') as mock_publish:
      service.handleSensorMessage(None, None, message)

    service.cache_manager.invalidate.assert_called_once()
    mock_publish.assert_not_called()

  def test_success_path_publishes_events(self):
    service = _service()
    service.schema_val.validateMessage.return_value = True
    scene = MagicMock(uid='scene1', name='Scene 1')
    scene.processSensorData.return_value = True
    service.cache_manager.sceneWithSensorID.return_value = scene
    message = self._message({'id': 'sensor1', 'value': 1, 'timestamp': '2026-01-01T00:00:00.000Z'})

    with patch('analytics.service.publish_events') as mock_publish:
      service.handleSensorMessage(None, None, message)

    mock_publish.assert_called_once_with(scene, '2026-01-01T00:00:00.000Z', service.pubsub.publish)

  def test_rewrite_all_time_overrides_timestamp(self):
    service = _service(rewrite_all_time=True)
    service.schema_val.validateMessage.return_value = True
    scene = MagicMock(uid='scene1', name='Scene 1')
    scene.processSensorData.return_value = True
    service.cache_manager.sceneWithSensorID.return_value = scene
    message = self._message({'id': 'sensor1', 'value': 1, 'timestamp': 'ignored'})

    with patch('analytics.service.publish_events') as mock_publish, \
         patch('analytics.service.get_epoch_time', return_value=200.0), \
         patch('analytics.service.get_iso_time', return_value='rewritten-ts'):
      service.handleSensorMessage(None, None, message)

    scene.processSensorData.assert_called_once()
    call_jdata = scene.processSensorData.call_args.args[0]
    assert call_jdata['timestamp'] == 'rewritten-ts'
    mock_publish.assert_called_once_with(scene, 'rewritten-ts', service.pubsub.publish)


class TestHandleDatabaseMessage:

  def test_update_command_calls_both_updaters(self):
    service = _service()
    service.updateSubscriptions = MagicMock()
    service.updateRegulateCache = MagicMock()
    message = SimpleNamespace(payload=b'update')

    service.handleDatabaseMessage(None, None, message)

    service.updateSubscriptions.assert_called_once()
    service.updateRegulateCache.assert_called_once()

  def test_other_command_is_noop(self):
    service = _service()
    service.updateSubscriptions = MagicMock()
    service.updateRegulateCache = MagicMock()
    message = SimpleNamespace(payload=b'noop')

    service.handleDatabaseMessage(None, None, message)

    service.updateSubscriptions.assert_not_called()
    service.updateRegulateCache.assert_not_called()

  def test_exception_in_updater_is_caught(self):
    service = _service()
    service.updateSubscriptions = MagicMock(side_effect=RuntimeError("boom"))
    service.updateRegulateCache = MagicMock()
    message = SimpleNamespace(payload=b'update')

    service.handleDatabaseMessage(None, None, message)  # must not raise


class TestOnConnect:

  def test_nonzero_rc_exits_process(self):
    service = _service()

    with pytest.raises(SystemExit):
      service.onConnect(None, None, None, 1)

  def test_zero_rc_subscribes(self):
    service = _service()
    service.updateSubscriptions = MagicMock()

    service.onConnect(None, None, None, 0)

    assert service.subscribed == set()
    service.updateSubscriptions.assert_called_once()
    service.pubsub.addCallback.assert_has_calls([
      call(PubSub.formatTopic(PubSub.CMD_DATABASE), service.handleDatabaseMessage),
      call(REID_DECISION_TOPIC, service.handleReidDecisionMessage),
    ])
    assert service.pubsub.addCallback.call_count == 2


class TestUpdateSubscriptions:

  def test_subscribes_to_scene_and_sensor_topics(self):
    service = _service()
    scene = SimpleNamespace(uid='scene1', sensors={'sensor1': object()})
    service.cache_manager.allScenes.return_value = [scene]

    service.updateSubscriptions()

    service.cache_manager.invalidate.assert_called_once()
    assert service.scenes == [scene]
    add_calls = [c.args[0] for c in service.pubsub.addCallback.call_args_list]
    assert PubSub.formatTopic(PubSub.DATA_SCENE, scene_id='scene1', thing_type='+') in add_calls
    assert PubSub.formatTopic(PubSub.DATA_SENSOR, sensor_id='sensor1') in add_calls

  def test_removes_stale_subscriptions(self):
    service = _service()
    stale_topic = 'stale/topic'
    service.subscribed = {(stale_topic, MagicMock())}
    service.cache_manager.allScenes.return_value = []

    service.updateSubscriptions()

    service.pubsub.removeCallback.assert_called_once_with(stale_topic)
    assert service.subscribed == set()


class TestCatalogPublish:

  def _tripwire_result(self, rows=None, errors=None):
    result = MagicMock()
    result.errors = errors
    result.get.return_value = rows or []
    return result

  def test_publish_tripwires_is_retained(self):
    service = _service()
    service.cache_manager.data_source.getTripwires.return_value = self._tripwire_result([
      {'name': 'tw', 'uid': 'u1', 'points': [[0, 0], [1, 1]]},
    ])

    service.publishTripwiresForScene(SimpleNamespace(uid='scene1'))

    service.pubsub.publish.assert_called_once()
    topic, payload = service.pubsub.publish.call_args.args
    kwargs = service.pubsub.publish.call_args.kwargs
    assert topic == PubSub.formatTopic(PubSub.DATA_CHILD_TRIPWIRES, scene_id='scene1')
    assert kwargs['qos'] == 1
    assert kwargs['retain'] is True
    assert orjson.loads(payload) == [
      {'title': 'tw', 'uuid': 'u1', 'points': [[0, 0], [1, 1]]},
    ]

  def test_publish_tripwires_skips_when_rest_fails(self):
    service = _service()
    service.cache_manager.data_source.getTripwires.return_value = self._tripwire_result(
      errors=['boom'])

    service.publishTripwiresForScene(SimpleNamespace(uid='scene1'))

    service.pubsub.publish.assert_not_called()

  def test_clears_retained_catalog_when_scene_removed(self):
    service = _service()
    service.scenes = [SimpleNamespace(uid='scene1', sensors={})]
    service.subscribed = set()
    service.cache_manager.allScenes.return_value = []

    service.updateSubscriptions()

    published = {
      call.args[0]: orjson.loads(call.args[1])
      for call in service.pubsub.publish.call_args_list
    }
    trip_topic = PubSub.formatTopic(PubSub.DATA_CHILD_TRIPWIRES, scene_id='scene1')
    roi_topic = PubSub.formatTopic(PubSub.DATA_CHILD_ROIS, scene_id='scene1')
    assert published[trip_topic] == []
    assert published[roi_topic] == []
    for call in service.pubsub.publish.call_args_list:
      assert call.kwargs['retain'] is True
      assert call.kwargs['qos'] == 1


class TestUpdateRegulateCache:

  def test_pops_scenes_no_longer_present(self):
    service = _service()
    service.regulate_cache = {'scene1': {}, 'scene2': {}}
    service.scenes = []

    service.updateRegulateCache()

    assert service.regulate_cache == {}

  def test_keeps_scenes_still_present(self):
    service = _service()
    service.regulate_cache = {'scene1': {}}
    service.scenes = [SimpleNamespace(uid='scene1')]

    service.updateRegulateCache()

    assert 'scene1' in service.regulate_cache


_SCENE_DATA_SCHEMA = (
  Path(__file__).resolve().parents[3]
  / "tracker"
  / "schema"
  / "scene-data.schema.json"
)


class TestHandleSceneDataMessageSchemaAndVisibility:

  def _message(self, payload_dict, scene_id='scene1', thing_type='person'):
    return SimpleNamespace(
      topic=f'scenescape/data/scene/{scene_id}/{thing_type}',
      payload=orjson.dumps(payload_dict),
    )

  def test_controller_shaped_payload_passes_real_schema_and_processes(self):
    service = _service()
    service.scene_data_schema_validator = SchemaValidation(
      str(_SCENE_DATA_SCHEMA), is_multi_message=False)
    scene = MagicMock()
    scene.getTrackedObjects.return_value = []
    service.cache_manager.sceneWithID.return_value = scene
    service.publishDetections = MagicMock()
    payload = {
      'id': 'scene1',
      'name': 'Demo',
      'timestamp': '2026-01-20T10:05:01.590Z',
      'unique_detection_count': 1,
      'rate': 10.0,
      'objects': [{
        'id': 'track-1',
        'type': 'person',
        'translation': [1.0, 2.0, 0.0],
        'velocity': [0.0, 0.0, 0.0],
        'size': [0.5, 0.5, 1.8],
        'rotation': [0, 0, 0, 1],
        'confidence': None,
      }],
    }

    service.handleSceneDataMessage(None, None, self._message(payload))

    scene.updateTrackedObjects.assert_called_once()
    scene.cameraSnapshot.return_value._updateVisible.assert_called_once()
    scene._updateEvents.assert_called_once()
    service.publishDetections.assert_called_once()

  def test_tracker_shaped_payload_passes_real_schema_and_processes(self):
    service = _service()
    service.scene_data_schema_validator = SchemaValidation(
      str(_SCENE_DATA_SCHEMA), is_multi_message=False)
    scene = MagicMock()
    scene.getTrackedObjects.return_value = []
    service.cache_manager.sceneWithID.return_value = scene
    service.publishDetections = MagicMock()
    payload = {
      'id': '3bc091c7-e449-46a0-9540-29c499bca18c',
      'name': 'Retail',
      'timestamp': '2026-01-20T10:05:01.590Z',
      'objects': [{
        'id': '8cce2bc7-51fc-4a6e-8c5d-a73ac72d3eb2',
        'category': 'person',
        'translation': [-0.33, 2.48, 0.0],
        'velocity': [-0.04, 0.2, 0.0],
        'size': [0.5, 0.5, 1.85],
        'rotation': [0, 0, 0, 1],
      }],
    }

    service.handleSceneDataMessage(None, None, self._message(payload))

    scene.updateTrackedObjects.assert_called_once()
    service.publishDetections.assert_called_once()

  def test_omitted_visibility_filled_before_events_on_real_scene(self):
    """Glue: ingest None visibility → FOV fill → events see non-empty list."""
    from analytics.adapters.scene_model import AnalyticsScene

    service = _service()
    scene = AnalyticsScene('Demo', None)
    scene.uid = 'scene1'
    scene.cameras['cam1'] = SimpleNamespace(
      cameraID='cam1',
      pose=SimpleNamespace(
        regionOfView=SimpleNamespace(isPointWithin=lambda pt: True),
        translation=SimpleNamespace(asNumpyCartesian=np.zeros(3)),
        quaternion_rotation=np.array([0, 0, 0, 1]), scale=[1, 1, 1]),
    )
    service.cache_manager.sceneWithID.return_value = scene
    service.publishDetections = MagicMock()

    captured = {}

    def _capture_events(detection_type, when, objects, publish_fn=None):
      captured['visibility'] = [getattr(o, 'visibility', None) for o in objects]

    scene._updateEvents = _capture_events

    payload = {
      'id': 'scene1',
      'name': 'Demo',
      'timestamp': '2026-01-20T10:05:01.590Z',
      'objects': [{
        'id': 'obj-1',
        'category': 'person',
        'translation': [1.0, 1.0, 0.0],
        'velocity': [0.0, 0.0, 0.0],
        'size': [0.5, 0.5, 1.8],
        'rotation': [0, 0, 0, 1],
      }],
    }

    service.handleSceneDataMessage(None, None, self._message(payload))

    assert captured.get('visibility') == [['cam1']]
    service.publishDetections.assert_called_once()


def _hierarchy_scene(uid, name, parent=None, transform=None):
  scene = AnalyticsScene(name, None)
  scene.uid = uid
  scene.parent = parent
  if transform is not None:
    scene.cameraPose = CameraPose(transform, None)
  return scene


def _scene_data_message(scene_id='child', thing_type='person', timestamp=100.0, **extra):
  payload = {
    'id': scene_id, 'name': 'Child', 'timestamp': get_iso_time(timestamp),
    'objects': [{'id': 't1', 'category': 'person', 'translation': [1.0, 2.0, 0.0]}],
  }
  payload.update(extra)
  return SimpleNamespace(
    topic=PubSub.formatTopic(PubSub.DATA_SCENE, scene_id=scene_id, thing_type=thing_type),
    payload=orjson.dumps(payload),
  )


def _published(service, topic):
  return [orjson.loads(c.args[1]) for c in service.pubsub.publish.call_args_list
          if c.args[0] == topic]


class TestHierarchyFlag:

  def test_init_stores_flag_and_defaults_off(self):
    with patch('analytics.service.SchemaValidation'), patch('analytics.service.PubSub'), \
         patch('analytics.service.CacheManager'):
      kwargs = dict(
        rewrite_all_time=False, mqtt_broker='broker', mqtt_auth='auth', rest_url='rest',
        rest_auth='rest-auth', client_cert='cert', root_cert='root',
        schema_file='schema.json', visibility_topic='regulated', data_source='rest')
      assert AnalyticsService(**kwargs).hierarchy is False
      assert AnalyticsService(hierarchy=True, **kwargs).hierarchy is True


def _clock(now):
  """get_epoch_time stand-in: parses timestamps like the real one, else returns *now*."""
  return lambda *args: _real_epoch_time(*args) if args else now


class TestPublishExternalDetections:

  def _handle(self, service, scene, message):
    service.cache_manager.sceneWithID.return_value = scene
    service.handleSceneDataMessage(None, None, message)

  def test_off_by_default(self):
    service = _service()
    self._handle(service, _hierarchy_scene('child', 'Child'), _scene_data_message())

    topics = [c.args[0] for c in service.pubsub.publish.call_args_list]
    assert PubSub.formatTopic(PubSub.DATA_EXTERNAL, scene_id='child', thing_type='person') \
      not in topics

  def test_publishes_envelope_and_objects_when_on(self):
    service = _service(hierarchy=True)
    scene = _hierarchy_scene('child', 'Child')
    self._handle(service, scene, _scene_data_message(rate=10.0))

    [external] = _published(
      service, PubSub.formatTopic(PubSub.DATA_EXTERNAL, scene_id='child', thing_type='person'))
    assert (external['id'], external['name']) == ('child', 'Child')
    assert external['timestamp'] == get_iso_time(100.0)
    assert [o['id'] for o in external['objects']] == ['t1']
    assert external['objects'][0]['translation'] == [1.0, 2.0, 0.0]

  @pytest.mark.parametrize('field', ['source_id', 'pose', 'track'])
  def test_strips_agent_publisher_fields(self, field):
    service = _service(hierarchy=True)
    self._handle(service, _hierarchy_scene('child', 'Child'),
                 _scene_data_message(**{field: 'x'}))

    [external] = _published(
      service, PubSub.formatTopic(PubSub.DATA_EXTERNAL, scene_id='child', thing_type='person'))
    assert field not in external

  def test_never_carries_reid_embedding(self):
    service = _service(hierarchy=True)
    scene = _hierarchy_scene('child', 'Child')
    message = _scene_data_message()
    payload = orjson.loads(message.payload)
    payload['objects'][0]['metadata'] = {'reid': {'embedding_vector': [0.1] * 4}}
    message.payload = orjson.dumps(payload)
    self._handle(service, scene, message)

    [external] = _published(
      service, PubSub.formatTopic(PubSub.DATA_EXTERNAL, scene_id='child', thing_type='person'))
    assert 'reid' not in external['objects'][0].get('metadata', {})

  def test_includes_sensor_readings(self):
    service = _service(hierarchy=True)
    scene = _hierarchy_scene('child', 'Child')
    with patch('analytics.service.buildDetectionsList', return_value=[]) as build:
      self._handle(service, scene, _scene_data_message())

    external_call = build.call_args_list[-1]
    assert external_call.kwargs['include_sensors'] is True
    assert external_call.kwargs['withhold_reid'] is True

  def test_rate_limited_by_external_update_rate(self):
    service = _service(hierarchy=True)
    scene = _hierarchy_scene('child', 'Child')
    scene.external_update_rate = 1
    topic = PubSub.formatTopic(PubSub.DATA_EXTERNAL, scene_id='child', thing_type='person')

    with patch('analytics.service.get_epoch_time', side_effect=_clock(100.0)):
      self._handle(service, scene, _scene_data_message(timestamp=100.0))
    with patch('analytics.service.get_epoch_time', side_effect=_clock(100.5)):
      self._handle(service, scene, _scene_data_message(timestamp=100.5))
    with patch('analytics.service.get_epoch_time', side_effect=_clock(101.5)):
      self._handle(service, scene, _scene_data_message(timestamp=101.5))

    assert len(_published(service, topic)) == 2

  def test_root_scene_also_publishes(self):
    service = _service(hierarchy=True)
    self._handle(service, _hierarchy_scene('root', 'Root', parent=None),
                 _scene_data_message(scene_id='root'))

    assert _published(
      service, PubSub.formatTopic(PubSub.DATA_EXTERNAL, scene_id='root', thing_type='person'))


class TestRepublishEvents:

  TRANSFORM = {'translation': [10, 20, 0], 'rotation': [0, 0, 0], 'scale': [1, 1, 1]}

  def _event(self, **metadata):
    obj = {'id': 'o1', 'translation': [1.0, 2.0, 0.0]}
    return {
      'scene_id': 'child', 'scene_name': 'Child', 'region_id': 'r1',
      'objects': [dict(obj)], 'entered': [dict(obj)],
      'exited': [{'object': dict(obj), 'dwell': 1.0}],
      'metadata': {'points': [[0.0, 0.0], [1.0, 0.0]], **metadata},
    }

  def _message(self, event, scene_id='child'):
    return SimpleNamespace(
      topic=PubSub.formatTopic(PubSub.EVENT, region_type='region', event_type='objects',
                               scene_id=scene_id, region_id='r1'),
      payload=orjson.dumps(event),
    )

  def _service_with(self, *scenes):
    service = _service(hierarchy=True)
    by_uid = {s.uid: s for s in scenes}
    service.cache_manager.sceneWithID.side_effect = by_uid.get
    service.cache_manager.sceneWithRemoteChildID.return_value = None
    return service

  def test_republishes_on_parent_topic_in_parent_frame(self):
    parent = _hierarchy_scene('parent', 'Parent')
    child = _hierarchy_scene('child', 'Child', parent='parent', transform=self.TRANSFORM)
    service = self._service_with(parent, child)

    service.republishEvents(None, None, self._message(self._event()))

    topic = PubSub.formatTopic(PubSub.EVENT, region_type='region', event_type='objects',
                               scene_id='parent', region_id='r1')
    [event] = _published(service, topic)
    assert event['objects'][0]['translation'] == pytest.approx([11.0, 22.0, 0.0])
    assert event['entered'][0]['translation'] == pytest.approx([11.0, 22.0, 0.0])
    assert event['exited'][0]['object']['translation'] == pytest.approx([11.0, 22.0, 0.0])
    assert np.allclose(event['metadata']['points'], [[10.0, 20.0], [11.0, 20.0]])
    assert event['scene_id'] == 'child'

  def test_from_child_scene_chain(self):
    parent = _hierarchy_scene('parent', 'Parent')
    child = _hierarchy_scene('child', 'Child', parent='parent', transform=self.TRANSFORM)
    service = self._service_with(parent, child)

    service.republishEvents(None, None, self._message(self._event()))
    service.republishEvents(None, None, self._message(self._event(from_child_scene='Grand')))

    first, second = [orjson.loads(c.args[1]) for c in service.pubsub.publish.call_args_list]
    assert first['metadata']['from_child_scene'] == 'Child'
    assert second['metadata']['from_child_scene'] == 'Child > Grand'

  @pytest.mark.parametrize('payload', [b'not json', b'[]', b'{"metadata": 1}'])
  def test_drops_invalid_payload(self, payload):
    service = self._service_with()
    message = self._message({})
    message.payload = payload

    service.republishEvents(None, None, message)

    service.pubsub.publish.assert_not_called()

  def test_drops_unknown_sender(self):
    service = self._service_with()

    service.republishEvents(None, None, self._message(self._event()))

    service.pubsub.publish.assert_not_called()

  def test_drops_sender_without_parent(self):
    child = _hierarchy_scene('child', 'Child', parent=None, transform=self.TRANSFORM)
    service = self._service_with(child)

    service.republishEvents(None, None, self._message(self._event()))

    service.pubsub.publish.assert_not_called()

  def test_drops_sender_without_transform(self):
    parent = _hierarchy_scene('parent', 'Parent')
    child = _hierarchy_scene('child', 'Child', parent='parent')
    service = self._service_with(parent, child)

    service.republishEvents(None, None, self._message(self._event()))

    service.pubsub.publish.assert_not_called()

  def test_drops_event_when_parent_scene_missing(self):
    child = _hierarchy_scene('child', 'Child', parent='gone', transform=self.TRANSFORM)
    service = self._service_with(child)

    service.republishEvents(None, None, self._message(self._event()))

    service.pubsub.publish.assert_not_called()


class TestHierarchySubscriptions:

  def _event_topic(self, uid):
    return PubSub.formatTopic(PubSub.EVENT, region_type='+', event_type='+',
                              scene_id=uid, region_id='+')

  def _subscribed_topics(self, service):
    return [c.args[0] for c in service.pubsub.addCallback.call_args_list]

  def test_child_scene_event_subscription_when_on(self):
    service = _service(hierarchy=True)
    child = SimpleNamespace(uid='child', sensors={}, parent='parent')
    root = SimpleNamespace(uid='parent', sensors={}, parent=None)
    service.cache_manager.allScenes.return_value = [child, root]

    service.updateSubscriptions()

    topics = self._subscribed_topics(service)
    assert self._event_topic('child') in topics
    assert self._event_topic('parent') not in topics
    service.pubsub.addCallback.assert_any_call(self._event_topic('child'), service.republishEvents)

  def test_no_event_subscription_when_off(self):
    service = _service(hierarchy=False)
    child = SimpleNamespace(uid='child', sensors={}, parent='parent')
    service.cache_manager.allScenes.return_value = [child]

    service.updateSubscriptions()

    assert self._event_topic('child') not in self._subscribed_topics(service)
