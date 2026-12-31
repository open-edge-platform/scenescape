# SPDX-FileCopyrightText: (C) 2025 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Pipeline generation module for Scenescape."""

from .common_types import (
  PipelineConfigurationError,
  PipelineGenerationNotImplementedError,
  PipelineGenerationValueError,
)

# Lazy imports for classes that might have heavy dependencies
def __getattr__(name):
  if name == "PipelineConfigGenerator":
    from .config_generator import PipelineConfigGenerator
    return PipelineConfigGenerator
  elif name == "PipelineGenerator":
    from .pipeline_generator import PipelineGenerator
    return PipelineGenerator
  elif name == "generate_pipeline_string_from_dict":
    from .config_generator import generate_pipeline_string_from_dict
    return generate_pipeline_string_from_dict
  elif name == "load_model_config":
    from .config_generator import load_model_config
    return load_model_config
  else:
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")

__all__ = [
  # Exceptions - lightweight, safe to import directly
  'PipelineConfigurationError',
  'PipelineGenerationNotImplementedError',
  'PipelineGenerationValueError',

  # Heavy dependency classes - imported lazily
  'PipelineConfigGenerator',
  'PipelineGenerator',
  'generate_pipeline_string_from_dict',
  'load_model_config',
]
