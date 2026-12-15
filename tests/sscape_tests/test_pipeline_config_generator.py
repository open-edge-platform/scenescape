# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Opt-in track annotation uses the existing DLSPS parameter mapping."""

import json
from unittest.mock import MagicMock

import pytest

from manager.ppl_generator import config_generator
from manager.kubeclient import KubeClient


@pytest.mark.parametrize('enabled', [None, False, True])
@pytest.mark.parametrize('scene_uid', [None, '', 'scene-a', 'scene-b'])
def test_track_annotation_parameter(monkeypatch, enabled, scene_uid):
  generator = MagicMock()
  generator.generate.return_value = 'sscape_post_inference_data_publish name=datapublisher'
  generator.get_metadata_policy.return_value = 'detectionPolicy'
  monkeypatch.setattr(config_generator, 'create_pipeline_generator_from_dict',
                      lambda _settings: generator)
  settings = {'name': 'Camera', 'sensor_id': 'cam-1'}
  if scene_uid is not None:
    settings['scene_uid'] = scene_uid
  if enabled is not None:
    settings['annotate_track_ids'] = enabled
  config = config_generator.PipelineConfigGenerator(settings).get_config_as_dict()
  pipeline = config['config']['pipelines'][0]
  assert pipeline['parameters']['properties']['annotate_track_ids']['element'] == {
    'name': 'datapublisher', 'property': 'annotate-track-ids'}
  payload = pipeline['payload']['parameters']
  assert pipeline['parameters']['properties']['track_topic']['element'] == {
    'name': 'datapublisher', 'property': 'track-topic'}
  if scene_uid:
    assert payload['track_topic'] == f'scenescape/regulated/scene/{scene_uid}'
  else:
    assert 'track_topic' not in payload
  if enabled:
    assert payload['annotate_track_ids'] is True
  else:
    assert 'annotate_track_ids' not in payload


@pytest.mark.parametrize('labels, expected', [
  (None, None),
  ('', None),
  ('person, car\nbicycle', 'person,car,bicycle'),
])
def test_detection_labels_payload(monkeypatch, labels, expected):
  generator = MagicMock()
  generator.generate.return_value = 'sscape_post_inference_data_publish name=datapublisher'
  generator.get_metadata_policy.return_value = 'detectionPolicy'
  monkeypatch.setattr(config_generator, 'create_pipeline_generator_from_dict',
                      lambda _settings: generator)
  settings = {'name': 'Camera', 'sensor_id': 'cam-1'}
  if labels is not None:
    settings['detection_labels'] = labels
  config = config_generator.PipelineConfigGenerator(settings).get_config_as_dict()
  payload = config['config']['pipelines'][0]['payload']['parameters']
  # DLSPS2 injects every payload value as "property=value", so an empty value
  # would render as "detection-labels= ! next" and break pipeline linking.
  if expected is None:
    assert 'detection_labels' not in payload
  else:
    assert payload['detection_labels'] == expected


@pytest.mark.parametrize('scene_uid', [None, 'scene-a', 'scene-b'])
def test_startup_camera_track_topic(monkeypatch, scene_uid):
  generator = MagicMock()
  generator.generate.return_value = 'sscape_post_inference_data_publish name=datapublisher'
  generator.get_metadata_policy.return_value = 'detectionPolicy'
  monkeypatch.setattr(config_generator, 'create_pipeline_generator_from_dict',
                      lambda _settings: generator)
  camera = {'name': 'Camera', 'uid': 'cam-1', 'scene': scene_uid,
            'annotate_track_ids': True}
  kubeclient = KubeClient.__new__(KubeClient)
  kubeclient.rest = MagicMock()
  kubeclient.rest.getCameras.return_value = {'results': [camera]}
  kubeclient.save = MagicMock(side_effect=kubeclient.generatePipelineConfiguration)

  kubeclient.initializeCameras()

  kubeclient.save.assert_called_once()
  settings = kubeclient.save.call_args.args[0]
  assert settings['scene_uid'] == scene_uid
  config = json.loads(kubeclient.generatePipelineConfiguration(settings))
  payload = config['config']['pipelines'][0]['payload']['parameters']
  assert payload['annotate_track_ids'] is True
  if scene_uid:
    assert payload['track_topic'] == f'scenescape/regulated/scene/{scene_uid}'
  else:
    assert 'track_topic' not in payload
