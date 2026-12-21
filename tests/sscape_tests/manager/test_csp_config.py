# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Content-Security-Policy shipped in the manager Apache configuration."""

import re
from pathlib import Path

CONFIG_DIR = Path(__file__).resolve().parents[3] / "manager" / "config"
DEFAULT_CONF = (CONFIG_DIR / "000-default.conf").read_text(encoding="utf-8")
OPENCV_CONF = (CONFIG_DIR / "csp-opencv.conf").read_text(encoding="utf-8")


def _script_src():
  policy = re.search(r'Header set Content-Security-Policy "([^"]+)"', DEFAULT_CONF).group(1)
  return re.search(r"script-src ([^;]+);", policy).group(1).split()


def test_default_policy_has_no_unsafe_eval():
  assert "'unsafe-eval'" not in DEFAULT_CONF
  assert "'unsafe-eval'" not in _script_src()


def test_script_src_has_no_wildcard_origins():
  assert not [source for source in _script_src() if "*" in source]


def test_opencv_exception_is_limited_to_the_pages_loading_opencv():
  match = re.search(r'<LocationMatch "([^"]+)">', OPENCV_CONF)
  pattern = re.compile(match.group(1))
  uid = "123e4567-e89b-12d3-a456-426614174000"
  for path in ("/cam/calibrate/7", f"/scene/detail/{uid}/"):
    assert pattern.match(path), path
  for path in ("/", f"/{uid}/", "/scene/list/", "/cam/list/", "/admin/", "/cam/calibrate/7/x"):
    assert not pattern.match(path), path
  assert "Include /etc/apache2/sites-available/csp-opencv.conf" in DEFAULT_CONF
