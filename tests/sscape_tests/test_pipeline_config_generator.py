# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Opt-in track annotation uses the existing DLSPS parameter mapping."""

import json
from unittest.mock import MagicMock

import pytest

from manager.ppl_generator import PipelineConfigurationError, PipelineGenerationValueError, config_generator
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


@pytest.fixture
def config_folder(monkeypatch, tmp_path):
  monkeypatch.setenv('MODEL_CONFIGS_FOLDER', str(tmp_path))
  return tmp_path


def test_missing_default_model_config_is_a_configuration_error(config_folder):
  with pytest.raises(PipelineConfigurationError, match='does not exist'):
    config_generator.load_model_config(None)


@pytest.mark.parametrize('content', ['{not json', '[]', '{"model": 1}'])
def test_unusable_model_config_file_is_a_configuration_error(config_folder, content):
  (config_folder / 'custom.json').write_text(content, encoding='utf-8')
  with pytest.raises(PipelineConfigurationError):
    config_generator.load_model_config('custom.json')


def test_missing_named_model_config_is_a_request_error(config_folder):
  with pytest.raises(PipelineGenerationValueError, match='does not exist') as raised:
    config_generator.load_model_config('chosen-by-client.json')
  assert not isinstance(raised.value, PipelineConfigurationError)
