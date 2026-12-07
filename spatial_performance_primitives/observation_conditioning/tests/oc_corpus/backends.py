# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The backends for tests: the reference classes, and the native module when it is built."""

import os

import pytest

from observation_conditioning import BACKEND_ENV


def native_required():
  """True when OBSERVATION_CONDITIONING_BACKEND=native: a missing extension must fail."""
  return os.environ.get(BACKEND_ENV, "").strip().lower() == "native"


def native():
  """observation_conditioning._native; the calling test module is skipped when the extension is
  not built, unless the native backend is required."""
  if native_required():
    from observation_conditioning import _native
    return _native
  return pytest.importorskip("observation_conditioning._native", reason="native extension not built")


def reference():
  """The reference (cleaned MVP) classes, whatever the selected backend."""
  from observation_conditioning.amodal_reasoner import AmodalReasoner
  from observation_conditioning.intersection_map import DepthMap
  return AmodalReasoner, DepthMap
