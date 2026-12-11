# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#
# Vendored from scenescape-v2-architecture/algorithms/amodalreasoner.
# See NOTICE in this package for provenance requirements.

"""Observation conditioning (amodal / scene-projection) for frustum Gaussians.

`AmodalReasoner` and `DepthMap` come from one of two backends with the same API (design §5.6):

- ``native``: the C++ library through the `_observation_conditioning_cpp` extension
  (`_native.py`); needs only NumPy.
- ``python``: the reference implementation (`amodal_reasoner.py`, `intersection_map.py`); needs
  Open3D and SciPy.

The environment variable ``OBSERVATION_CONDITIONING_BACKEND`` selects it: ``auto`` (the default:
native if the extension imports, else python with one warning), ``native`` (a missing extension
is an error) or ``python``. The choice is made on first use, so importing the package loads
neither the extension nor Open3D; `backend()` reports it.
"""

import os
import threading
import warnings

__all__ = ["AmodalReasoner", "DepthMap", "backend", "BACKEND_ENV", "BACKENDS"]

BACKEND_ENV = "OBSERVATION_CONDITIONING_BACKEND"
BACKENDS = ("auto", "native", "python")

_lock = threading.Lock()
_selected = None  # (backend name, {class name: class}) once resolved


def _load(choice):
  """The backend name and classes for a BACKEND_ENV value (None means auto)."""
  choice = (choice or "auto").strip().lower()
  if choice not in BACKENDS:
    raise ValueError(f"{BACKEND_ENV} must be one of {', '.join(BACKENDS)}, got {choice!r}")
  if choice != "python":
    try:
      from . import _native
    except ImportError as exc:
      if choice == "native":
        raise ImportError(f"{BACKEND_ENV}=native, but the native extension is unavailable: "
                          f"{exc}") from exc
      warnings.warn(f"observation_conditioning: native extension unavailable ({exc}); using the "
                    f"Python reference backend", RuntimeWarning, stacklevel=4)
    else:
      return "native", {"AmodalReasoner": _native.AmodalReasoner, "DepthMap": _native.DepthMap}
  from .amodal_reasoner import AmodalReasoner
  from .intersection_map import DepthMap
  return "python", {"AmodalReasoner": AmodalReasoner, "DepthMap": DepthMap}


def _resolve():
  global _selected
  with _lock:
    if _selected is None:
      _selected = _load(os.environ.get(BACKEND_ENV))
    return _selected


def backend():
  """The active backend, "native" or "python" (resolved on first use)."""
  return _resolve()[0]


def __getattr__(name):
  if name in ("AmodalReasoner", "DepthMap"):
    return _resolve()[1][name]
  raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
