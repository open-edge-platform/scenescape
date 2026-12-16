#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for GPU DRI compose-file resolution."""

import os
from unittest.mock import patch

from tests.utils.profiles import (
  FULL_STACK, FULL_STACK_TRACKER, PROFILE_REGISTRY, _host_has_dri, resolve_compose_files,
  tracker_variant,
)

TEST_NAME = "NEX-T22100"

_RETAIL = "tests/compose/dlstreamer/compose.retail-video.yml"
_QUEUING = "tests/compose/dlstreamer/compose.queuing-video.yml"
_OTHER = "tests/compose/compose.scene.yml"
_POSITIONING = "tests/compose/compose.positioning.yml"
_RETAIL_DRI = "tests/compose/dlstreamer/compose.gpu-dri-retail.yml"
_QUEUING_DRI = "tests/compose/dlstreamer/compose.gpu-dri-queuing.yml"

# S_IFMT / S_IFCHR as mode bits (stat.S_IFMT is a function in Python 3).
_S_IFMT = 0o170000
_S_IFCHR = 0o020000


def _fake_char_device_stat(target_path):
  """Return an os.stat stand-in that reports *target_path* as a char device."""
  real_stat = os.stat

  def fake_stat(path, *args, **kwargs):
    result = real_stat(path, *args, **kwargs)
    if os.path.abspath(path) == os.path.abspath(target_path):
      mode = (result.st_mode & ~_S_IFMT) | _S_IFCHR
      return os.stat_result((
        mode, result.st_ino, result.st_dev, result.st_nlink, result.st_uid,
        result.st_gid, result.st_size, result.st_atime, result.st_mtime,
        result.st_ctime,
      ))
    return result

  return fake_stat


def test_resolve_compose_files_skips_missing_dri(tmp_path):
  """No DRI overrides when the DRM path does not exist."""
  missing = tmp_path / "missing-dri"
  files = resolve_compose_files((_RETAIL, _QUEUING, _OTHER), dri_path=str(missing))
  assert files == (_RETAIL, _QUEUING, _OTHER, _POSITIONING)


def test_resolve_compose_files_skips_empty_dri_directory(tmp_path):
  """Empty /dev/dri (common on WSL) must not enable GPU device mounts."""
  empty = tmp_path / "dri"
  empty.mkdir()
  files = resolve_compose_files((_RETAIL, _QUEUING), dri_path=str(empty))
  assert files == (_RETAIL, _QUEUING)


def test_resolve_compose_files_skips_non_char_entries(tmp_path):
  """Regular files under dri_path are not usable DRM nodes."""
  dri = tmp_path / "dri"
  dri.mkdir()
  (dri / "card0").write_text("")
  assert _host_has_dri(str(dri)) is False
  files = resolve_compose_files((_RETAIL,), dri_path=str(dri))
  assert files == (_RETAIL,)
  assert _RETAIL_DRI not in files


def test_resolve_compose_files_appends_overrides_for_char_devices(tmp_path):
  """Character device nodes under dri_path enable matching GPU overrides."""
  dri = tmp_path / "dri"
  dri.mkdir()
  card = dri / "card0"
  card.write_text("")

  with patch("tests.utils.profiles.os.stat", side_effect=_fake_char_device_stat(card)):
    assert _host_has_dri(str(dri)) is True
    files = resolve_compose_files((_OTHER, _RETAIL, _QUEUING), dri_path=str(dri))

  assert _RETAIL_DRI in files
  assert _QUEUING_DRI in files
  assert _POSITIONING in files
  assert files.index(_RETAIL) < files.index(_RETAIL_DRI)


def test_resolve_compose_files_adds_positioning_for_tracker(tmp_path):
  """Tracker test profiles include the Positioning broker identity service."""
  tracker = "tests/compose/compose.tracker.yml"
  files = resolve_compose_files((tracker,), dri_path=str(tmp_path / "missing-dri"))
  assert files == (tracker, _POSITIONING)


def test_ptz_profiles_layer_the_controller_override_after_the_scene_service(tmp_path):
  """PTZ Controller profiles override compose.scene.yml and still get the Positioning service."""
  from tests.utils.profiles import PROFILE_REGISTRY, PTZ_ENFORCE, PTZ_SHADOW
  expected = {
    PTZ_ENFORCE.name: (PTZ_ENFORCE, "tests/compose/compose.scene-ptz.yml",
                       "CONTROLLER_PTZ_ENABLED"),
    PTZ_SHADOW.name: (PTZ_SHADOW, "tests/compose/compose.scene-ptz-shadow.yml",
                      "CONTROLLER_PTZ_SHADOW_MODE"),
  }
  for name, (profile, override, flag) in expected.items():
    assert PROFILE_REGISTRY[name] is profile
    files = resolve_compose_files(profile.compose_files, dri_path=str(tmp_path / "missing-dri"))
    assert files.index(_OTHER) < files.index(override)
    assert _POSITIONING in files
    with open(override, encoding="utf-8") as compose_file:
      assert flag in compose_file.read()


def test_tracker_variant_swaps_scene_for_tracker_and_enables_analytics_hierarchy():
  """FULL_STACK_TRACKER drops the Controller and adds Tracker plus the Analytics flag override."""
  files = FULL_STACK_TRACKER.compose_files
  assert _OTHER not in files
  assert "scene" not in FULL_STACK_TRACKER.wait_for
  assert "tracker" in FULL_STACK_TRACKER.wait_for
  assert files.index("tests/compose/compose.analytics.yml") \
    < files.index("tests/compose/compose.analytics-hierarchy.yml")
  assert PROFILE_REGISTRY[FULL_STACK_TRACKER.name] is FULL_STACK_TRACKER
  assert _OTHER in FULL_STACK.compose_files
  with open("tests/compose/compose.analytics-hierarchy.yml", encoding="utf-8") as compose_file:
    assert "--hierarchy" in compose_file.read()


def test_tracker_variant_without_analytics_has_no_hierarchy_override():
  """Profiles without the Analytics service must not gain an override for it."""
  from tests.utils.profiles import ServiceProfile
  profile = ServiceProfile(name="bare", compose_files=(_OTHER,))
  assert tracker_variant(profile).compose_files == ("tests/compose/compose.tracker.yml",)
