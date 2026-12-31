# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Backend selection through OBSERVATION_CONDITIONING_BACKEND (design §5.6)."""

import os
import subprocess
import sys
import warnings
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import observation_conditioning  # noqa: E402
from observation_conditioning import BACKEND_ENV  # noqa: E402
from oc_corpus import backends  # noqa: E402

REFERENCE = backends.reference()


def test_python_selects_the_reference_classes():
  name, classes = observation_conditioning._load("python")
  assert name == "python"
  assert (classes["AmodalReasoner"], classes["DepthMap"]) == REFERENCE


@pytest.mark.parametrize("value", ["native", "auto", None, " Native "])
def test_native_and_auto_select_the_extension(value):
  native = backends.native()
  name, classes = observation_conditioning._load(value)
  assert name == "native"
  assert classes == {"AmodalReasoner": native.AmodalReasoner, "DepthMap": native.DepthMap}


@pytest.fixture
def without_extension(monkeypatch):
  """Make `from . import _native` fail as it does when the extension is not built."""
  monkeypatch.setitem(sys.modules, "observation_conditioning._native", None)
  monkeypatch.delattr(observation_conditioning, "_native", raising=False)


def test_auto_falls_back_to_the_reference_with_a_warning(without_extension):
  with pytest.warns(RuntimeWarning, match="Python reference backend"):
    name, classes = observation_conditioning._load("auto")
  assert name == "python"
  assert (classes["AmodalReasoner"], classes["DepthMap"]) == REFERENCE


def test_native_without_the_extension_is_an_error(without_extension):
  with pytest.raises(ImportError, match=f"{BACKEND_ENV}=native"):
    observation_conditioning._load("native")


def test_unknown_backend_is_rejected():
  with pytest.raises(ValueError, match="auto, native, python"):
    observation_conditioning._load("cuda")


def test_the_selection_is_made_once_and_reported(monkeypatch):
  monkeypatch.setattr(observation_conditioning, "_selected", None)
  monkeypatch.setenv(BACKEND_ENV, "python")
  assert observation_conditioning.backend() == "python"
  assert observation_conditioning.AmodalReasoner is REFERENCE[0]
  assert observation_conditioning.DepthMap is REFERENCE[1]
  monkeypatch.setenv(BACKEND_ENV, "native")  # later changes do not switch the backend
  assert observation_conditioning.backend() == "python"


def test_the_active_backend_follows_the_environment():
  expected = os.environ.get(BACKEND_ENV, "auto").strip().lower()
  if expected == "auto":
    expected = "native" if _extension_built() else "python"
  assert observation_conditioning.backend() == expected


def test_unknown_attributes_raise_attribute_error():
  with pytest.raises(AttributeError, match="no attribute 'Missing'"):
    observation_conditioning.Missing  # noqa: B018


def _extension_built():
  try:
    import observation_conditioning._native  # noqa: F401
  except ImportError:
    return False
  return True


def _imports_after(statement, backend):
  """Modules of interest that are loaded after `statement` in a fresh interpreter."""
  probe = (f"import sys; {statement}; "
           "print(' '.join(m for m in ('open3d', 'scipy', 'observation_conditioning._native') "
           "if m in sys.modules))")
  env = {**os.environ, BACKEND_ENV: backend,
         "PYTHONPATH": os.pathsep.join(sys.path)}
  result = subprocess.run([sys.executable, "-c", probe], env=env, capture_output=True, text=True,
                          check=True)
  return set(result.stdout.split())


def test_importing_the_package_loads_no_backend():
  assert _imports_after("import observation_conditioning", "auto") == set()


def test_the_native_backend_needs_neither_open3d_nor_scipy():
  backends.native()
  with warnings.catch_warnings():
    loaded = _imports_after("from observation_conditioning import AmodalReasoner", "native")
  assert loaded == {"observation_conditioning._native"}
