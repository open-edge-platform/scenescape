# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Shared fixtures for autocalibration/tools unit tests."""

import importlib.util
from pathlib import Path

import pytest

_LOADER_PATH = Path(__file__).resolve().parents[3] / "autocalibration" / "tools" / "ondemand_model_loader.py"

@pytest.fixture
def loader(tmp_path, monkeypatch):
  """Load the autocalibration loader by path (mapping/tools has a same-named module), with MODEL_DIR in tmp_path."""
  spec = importlib.util.spec_from_file_location("autocalibration_ondemand_model_loader", _LOADER_PATH)
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  monkeypatch.setattr(module, "MODEL_DIR", str(tmp_path))
  return module
