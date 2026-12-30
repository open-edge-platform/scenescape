# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Adds osm_import/src to sys.path so osm_import can be imported without Docker."""

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[3] / "osm_import" / "src"

if str(_SRC) not in sys.path:
  sys.path.insert(0, str(_SRC))
