# SPDX-FileCopyrightText: (C) 2025-2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import copy
import json
import os
import re
from pathlib import Path
import cv2
import numpy as np
from .common_types import PipelineConfigurationError, PipelineGenerationValueError
from .pipeline_generator import PipelineGenerator

DEFAULT_MODEL_CONFIG = 'model_config.json'

def load_model_config(modelconfig_name=None):
  """Load model-config JSON from MODEL_CONFIGS_FOLDER.

  Restricts ``modelconfig_name`` to a basename and verifies the resolved path
  stays within the configured model-configs directory (blocks traversal and
  symlink escapes). OS errors are reported without filesystem path details.
  """
  configs_folder = Path(
    os.environ.get('MODEL_CONFIGS_FOLDER', '/models/model_configs')).resolve()
  # `or` handles empty/None names the same way create-time defaults do
  filename = Path(modelconfig_name or DEFAULT_MODEL_CONFIG).name
  if not filename or filename in ('.', '..'):
    raise PipelineGenerationValueError("Model config filename cannot be empty.")

  model_config_path = (configs_folder / filename).resolve()
  try:
    model_config_path.relative_to(configs_folder)
  except ValueError as e:
    raise PipelineGenerationValueError("Invalid model config path.") from e

  if not model_config_path.is_file():
    # A name chosen by the caller is a bad request; the default file is part of the deployment
    error_class = PipelineConfigurationError if filename == DEFAULT_MODEL_CONFIG \
        else PipelineGenerationValueError
    raise error_class(f"Model config file '{filename}' does not exist.")

  # The file exists, so anything wrong with its content or access is a server-side problem
  try:
    with open(model_config_path, 'r') as f:
      model_config = json.load(f)
  except json.JSONDecodeError as e:
    raise PipelineConfigurationError(
      "Model config file is not valid JSON.") from e
  except OSError as e:
    raise PipelineConfigurationError(
      "Unable to read model config file.") from e

  # Enforce the expected {model_name: {params: ...}} shape so malformed
  # (but JSON-valid) configs fail with a clear message instead of crashing later.
  if not isinstance(model_config, dict):
    raise PipelineConfigurationError(
      "Model config file must contain a JSON object mapping model names to their config.")
  for model_name, entry in model_config.items():
    if not isinstance(entry, dict):
      raise PipelineConfigurationError(
        f"Model config entry for '{model_name}' must be a JSON object.")

  return model_config


# TODO: Move the method to pipeline_generator.py
def create_pipeline_generator_from_dict(form_data_dict):
  """Create PipelineGenerator object from data dictionary and model config.
  The function accesses the model config file from the filesystem, path to the folder
  is taken from the environment variable MODEL_CONFIGS_FOLDER, defaults to /models/model_configs.
  """
  # `or` operator is used on purpose because `modelconfig` key may exist with value set to None
  model_config = load_model_config(form_data_dict.get('modelconfig'))
  return PipelineGenerator(form_data_dict, model_config)


# TODO: Consider how to get rid of this method, otherwise move the method to pipeline_generator.py.
def generate_pipeline_string_from_dict(form_data_dict):
  """Generate camera pipeline string from form data dictionary and model config."""
  return create_pipeline_generator_from_dict(form_data_dict).generate()


class PipelineConfigGenerator:
  """Generates a DLSPS configuration JSON file from camera settings"""

  # TODO: move to a separate JSON file
  CONFIG_TEMPLATE = {
    "config": {
      "logging": {
        "C_LOG_LEVEL": "INFO",
        "PY_LOG_LEVEL": "INFO"
      },
      "pipelines": [
        {
          "name": "",
          "source": "gstreamer",
          "pipeline": "",
          "auto_start": True,
          "parameters": {
            "type": "object",
            "properties": {
              "undistort_config": {
                "element": {
                  "name": "cameraundistort0",
                  "property": "settings",
                  "format": "xml"
                },
                "type": "string"
              },
              "cameraid": {
                "element": {
                  "name": "datapublisher",
                  "property": "cameraid"
                },
                "type": "string"
              },
              "metadatagenpolicy": {
                "element": {
                  "name": "datapublisher",
                  "property": "metadatagenpolicy"
                },
                "type": "string",
                "description": "Meta data generation policy, one of detectionPolicy(default), detection3DPolicy, reidPolicy, classificationPolicy, ocrPolicy"
              },
              "publish_image": {
                "element": {
                  "name": "datapublisher",
                  "property": "publish-image"
                },
                "type": "boolean",
                "description": "Publish annotated JPEG frames to scenescape/image/camera/<cameraid> each frame"
              },
              "annotate_track_ids": {
                "element": {
                  "name": "datapublisher",
                  "property": "annotate-track-ids"
                },
                "type": "boolean",
                "description": "Add Analytics track GID labels to requested camera images (default off)"
              },
              "track_topic": {
                "element": {
                  "name": "datapublisher",
                  "property": "track-topic"
                },
                "type": "string"
              },
              "detection_labels": {
                "element": {
                  "name": "datapublisher",
                  "property": "detection-labels"
                },
                "type": "string",
                "description": "Comma-separated allow-list of detection categories (e.g. \"person,car\"). Empty publishes all."
              }
            }
          },
          "payload": {
            "parameters": {
              "undistort_config": "",
              "cameraid": "",
              "metadatagenpolicy": "",
              "publish_image": False,
              "detection_labels": ""
            }
          }
        }
      ]
    }
  }

  def __init__(self, camera_settings: dict, publish_frame: bool = True):
    self.name = camera_settings['name']
    self.camera_id = camera_settings['sensor_id']
    self.pipeline_generator = create_pipeline_generator_from_dict(camera_settings)
    self.metadata_policy = self.pipeline_generator.get_metadata_policy()

    # Deep copy to avoid mutating the class-level template
    self.config_dict = copy.deepcopy(
      PipelineConfigGenerator.CONFIG_TEMPLATE)

    pipeline_cfg = self.config_dict["config"]["pipelines"][0]
    pipeline_cfg["name"] = self.name

    use_camera_pipeline = camera_settings.get('use_camera_pipeline', False)
    user_provided_pipeline = camera_settings.get('camera_pipeline', '') if use_camera_pipeline else ''
    self.update_pipeline_string(user_provided_pipeline)

    if 'cameraundistort' in self.pipeline:
      intrinsics = self.get_camera_intrinsics_matrix(camera_settings)
      dist_coeffs = self.get_camera_dist_coeffs(camera_settings)
      pipeline_cfg["payload"]["parameters"]["undistort_config"] = self.generate_undistort_config_xml(
        intrinsics, dist_coeffs)

    pipeline_cfg["payload"]["parameters"]["cameraid"] = self.camera_id
    pipeline_cfg["payload"]["parameters"]["metadatagenpolicy"] = self.metadata_policy
    if camera_settings.get('scene_uid'):
      pipeline_cfg["payload"]["parameters"]["track_topic"] = (
        f"scenescape/regulated/scene/{camera_settings['scene_uid']}")
    if camera_settings.get('annotate_track_ids', False):
      pipeline_cfg["payload"]["parameters"]["annotate_track_ids"] = True

    # Add detection_labels if provided in camera_settings.
    # The new sscape_post_inference_data_publish element takes a comma-separated string;
    # it splits on comma+whitespace internally.
    if 'detection_labels' in camera_settings and camera_settings['detection_labels']:
      labels_list = [label for label in re.split(r'[\n,\s]+', camera_settings['detection_labels']) if label]
      pipeline_cfg["payload"]["parameters"]["detection_labels"] = ",".join(labels_list)

  def generate_undistort_config_xml(self,
                   camera_intrinsics: list[list[float]],
                   dist_coeffs: list[float]) -> str:
    intrinsics_matrix = np.array(camera_intrinsics, dtype=np.float32)
    dist_coeffs = np.array(dist_coeffs, dtype=np.float32)
    fs = cv2.FileStorage("", cv2.FILE_STORAGE_WRITE |
                         cv2.FILE_STORAGE_MEMORY)
    fs.write("cameraMatrix", intrinsics_matrix)
    fs.write("distCoeffs", dist_coeffs)
    xml_string = fs.releaseAndGetString()
    xml_string = xml_string.replace('\n', '').replace('\r', '')
    return xml_string

  def get_camera_intrinsics_matrix(
      self, camera_settings: dict) -> list[list[float]]:
    intrinsics_matrix = [[camera_settings['intrinsics_fx'], 0, camera_settings['intrinsics_cx']],
                         [0, camera_settings['intrinsics_fy'], camera_settings['intrinsics_cy']],
                         [0, 0, 1]]
    return intrinsics_matrix

  def get_camera_dist_coeffs(self, camera_settings: dict) -> list[float]:
    dist_coeffs = [
      camera_settings['distortion_k1'],
      camera_settings['distortion_k2'],
      camera_settings['distortion_p1'],
      camera_settings['distortion_p2'],
      camera_settings['distortion_k3']]
    return dist_coeffs

  def get_config_as_dict(self) -> dict:
    return self.config_dict

  def get_config_as_json(self) -> str:
    return json.dumps(self.config_dict, indent=2)

  def set_metadata_destination(self, output_path: str, output_type: str = "file", output_format: str = "json-lines"):
    """
    Sets the metadata destination in the pipeline.
    """
    pipeline_cfg = self.config_dict["config"]["pipelines"][0]
    pipeline_cfg["payload"]["destination"] = {"metadata": {"format": output_format, "type": output_type, "path": output_path}}
    return

  def update_pipeline_string(self, new_pipeline: str = ''):
    """
    Updates the pipeline string in the configuration.
    """
    if not new_pipeline:
      self.pipeline = self.pipeline_generator.generate()
    else:
      self.pipeline = new_pipeline
    self.config_dict["config"]["pipelines"][0]["pipeline"] = self.pipeline
    return

  @property
  def pipeline_generator(self) -> PipelineGenerator:
    return self._pipeline_generator

  @pipeline_generator.setter
  def pipeline_generator(self, value: PipelineGenerator):
    self._pipeline_generator = value
