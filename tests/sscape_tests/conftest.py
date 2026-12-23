#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""
Shared conftest for sscape_tests unit tests.

Sets up Django with the SQLite-based settings_unittest module before
any tests are collected.  Creates a ``manager`` package alias pointing
at ``manager/backend/manager/`` so that ``from manager.settings import *``
works on the host (inside Docker this mapping is done by the Dockerfile
COPY step).
"""

import functools
import importlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

# Directories that require C++ extensions not available on the host.
# Listed as paths relative to this conftest's directory.
_NATIVE_ONLY_DIRS = {"robot_vision"}

@functools.lru_cache(maxsize=None)
def _glbRendererWorks():
  """True when the real GLB renderer can be created.
  Probed in a child process: a broken EGL setup segfaults instead of raising.
  """
  probe = "import open3d.visualization.rendering as r; r.OffscreenRenderer(8, 8)"
  try:
    result = subprocess.run([sys.executable, "-c", probe], capture_output=True,
                            timeout=120, check=False)
  except (OSError, subprocess.TimeoutExpired):
    return False
  return result.returncode == 0

# Import controller module
_controller_src = Path(__file__).resolve().parent.parent.parent / "controller" / "src"
if str(_controller_src) not in sys.path:
  sys.path.insert(0, str(_controller_src))

def pytest_ignore_collect(collection_path, config):
  """Skip native-only suites and the legacy AprilTag rendering test."""
  if collection_path.is_dir() and collection_path.name in _NATIVE_ONLY_DIRS:
    return True
  if collection_path.name == "test_auto_cam.py" and collection_path.parent.name == "autocamcalib":
    return True

def pytest_collection_modifyitems(config, items):
  """Skip real GLB render tests when the renderer cannot run here."""
  marked = [item for item in items if item.get_closest_marker("real_glb_render")]
  if not marked or _glbRendererWorks():
    return
  skip = pytest.mark.skip(reason="needs the real GLB renderer (EGL)")
  for item in marked:
    item.add_marker(skip)

# Ensure repo root is on sys.path so "tests.sscape_tests.settings_unittest"
# and other top-level imports resolve.
_repo_root = Path(__file__).resolve().parents[2]
if str(_repo_root) not in sys.path:
  sys.path.insert(0, str(_repo_root))

# The Django app source lives at manager/backend/manager/ but is imported as
# ``manager`` (the Dockerfile copies it to $SCENESCAPE_HOME/manager/).
# On the host we create a sys.modules alias so ``from manager.settings``
# works without a container.
_manager_django_src = _repo_root / "manager" / "backend" / "manager"
if "manager" not in sys.modules and _manager_django_src.is_dir():
  spec = importlib.util.spec_from_file_location(
    "manager",
    _manager_django_src / "__init__.py",
    submodule_search_locations=[str(_manager_django_src)],
  )
  manager_mod = importlib.util.module_from_spec(spec)
  sys.modules["manager"] = manager_mod
  spec.loader.exec_module(manager_mod)

  # The Django settings does ``from manager.secrets import *``.  Inside
  # the container secrets.py lives alongside the app code; on the host
  # it is a generated file at manager/secrets/django/secrets.py.
  _secrets_file = _repo_root / "manager" / "secrets" / "django" / "secrets.py"
  if _secrets_file.is_file() and "manager.secrets" not in sys.modules:
    sec_spec = importlib.util.spec_from_file_location(
      "manager.secrets", _secrets_file,
    )
    sec_mod = importlib.util.module_from_spec(sec_spec)
    sys.modules["manager.secrets"] = sec_mod
    sec_spec.loader.exec_module(sec_mod)

  # templatetags live at manager/backend/manager/templatetags/ on the host but Django
  # expects them at manager/templatetags/ (as a sub-package of the app).
  _templatetags_dir = _repo_root / "manager" / "backend" / "manager" / "templatetags"
  if _templatetags_dir.is_dir() and "manager.templatetags" not in sys.modules:
    import types
    tt_mod = types.ModuleType("manager.templatetags")
    tt_mod.__path__ = [str(_templatetags_dir)]
    tt_mod.__package__ = "manager.templatetags"
    sys.modules["manager.templatetags"] = tt_mod

os.environ.setdefault(
  "DJANGO_SETTINGS_MODULE",
  "tests.sscape_tests.settings_unittest",
)

try:
  import django
  django.setup()
except Exception:
  # Django setup may fail if optional deps are missing; let pytest
  # report the error per-test rather than blocking all collection.
  pass


@pytest.fixture
def shutdown_uuid_managers(monkeypatch):
  """Shut down every UUIDManager created during the test.

  A manager reschedules a daemon timer whose callback references the manager,
  so without shutdown() it is never collected and its thread outlives the
  session. Objects reachable from such threads are not freed at interpreter
  exit, which makes Open3D report leaks and force exit code 1.
  """
  from controller.uuid_manager import UUIDManager

  managers = []
  original_init = UUIDManager.__init__

  def tracking_init(self, *args, **kwargs):
    original_init(self, *args, **kwargs)
    managers.append(self)

  monkeypatch.setattr(UUIDManager, "__init__", tracking_init)
  yield managers
  for manager in managers:
    manager.shutdown()


# Stand-ins for the GLB top-view renderer, used only when it cannot run here. Each entry is the
# (module, attribute) that manager code calls; only modules already imported are patched.
def _fakeOrthoView(*_args, **_kwargs):
  return np.zeros((4, 4, 3), dtype=np.uint8), 1.0, [0.0, 0.0]

def _fakeOrthoViewWithMask(*_args, **_kwargs):
  return np.zeros((4, 4, 3), dtype=np.uint8), 1.0, np.ones((4, 4), dtype=bool)

_GLB_RENDER_STUBS = (
  ("manager.glb_staging", "generateOrthoView", _fakeOrthoView),
  ("manager.models", "generateOrthoView", _fakeOrthoView),
  ("manager.glb_composite", "generateOrthoViewWithMask", _fakeOrthoViewWithMask),
)

@pytest.fixture(autouse=True)
def _stub_glb_render_without_egl(request, monkeypatch):
  """Keep GLB previews off the renderer when it cannot run; real-render tests opt out."""
  if request.node.get_closest_marker("real_glb_render") or request.node.get_closest_marker("no_glb_stub") or _glbRendererWorks():
    return
  for module_name, attr, fake in _GLB_RENDER_STUBS:
    module = sys.modules.get(module_name)
    if module is not None:
      monkeypatch.setattr(module, attr, fake)

@pytest.fixture
def node_runtime():
  """Skip locally when Node.js is missing; fail in CI so the JS suites cannot pass by skipping."""
  if shutil.which("node") is not None:
    return
  if os.environ.get("CI", "").strip().lower() in ("1", "true", "yes"):
    pytest.fail("node is required in CI for the geospatial JS tests")
  pytest.skip("node not on PATH")
