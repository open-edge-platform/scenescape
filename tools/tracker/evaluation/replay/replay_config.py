# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""replay_config.json of the robot-vision replay test (ReplayScenarioTests.cpp).

The replay takes the ``tracking`` block of the Tracker Service config (tracker/schema/config.schema.json)
as is, so it runs with the black-box run's filter, association and lifecycle settings; keys it does not
use are dropped.  A sweep adds variants, each a partial ``tracking`` override and an R scale factor:

  variants:
    - name: baseline
    - name: q_x0_1
      tracking: {filter: {process_noise: 1.0e-5}}
    - name: r_x4
      measurement_noise_scale: 4

``split_timestamps`` (temporary, see the Replay tool section of .github/plans/plan-observation-replay.md) lists
timestamps whose cameras the replay feeds in separate track() calls, in ``camera_order`` (the
harness's ``camera_order``) and then in file order, as when the live scheduler split them into
consecutive chunks.
"""

import copy
import re
from typing import Any, Dict, List, Optional, Sequence

# Tracking keys the replay applies (build_tracker_config() and AssociationConfig of the Tracker Service).
TRACKING_KEYS = (
  "time_chunking_rate_fps",
  "max_unreliable_time_s",
  "non_measurement_time_dynamic_s",
  "non_measurement_time_static_s",
  "association",
  "filter",
)
BASELINE = {"name": "baseline"}
_VARIANT_NAME = re.compile(r"^[A-Za-z0-9_-]+$")
_VARIANT_KEYS = {"name", "tracking", "measurement_noise_scale"}


def _merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
  """Recursive dict merge; values of *override* win."""
  result = copy.deepcopy(base)
  for key, value in override.items():
    if isinstance(value, dict) and isinstance(result.get(key), dict):
      result[key] = _merge(result[key], value)
    else:
      result[key] = copy.deepcopy(value)
  return result


def _check_override(name: str, override: Any) -> None:
  """A variant's partial tracking block: known keys, numbers where the replay expects them."""
  if not isinstance(override, dict):
    raise ValueError(f"variant {name}: tracking must be a mapping")
  unknown = set(override) - set(TRACKING_KEYS)
  if unknown:
    raise ValueError(f"variant {name}: unknown tracking keys {sorted(unknown)}")
  numbers = {key: value for key, value in override.items() if key not in ("association", "filter")}
  numbers.update({f"filter.{key}": value for key, value in (override.get("filter") or {}).items()})
  for key, value in numbers.items():
    if isinstance(value, bool) or not isinstance(value, (int, float)):
      raise ValueError(f"variant {name}: {key} must be a number, got {value!r} "
                       "(YAML 1.1 reads 1e-5 as a string; write 1.0e-5)")


def _variant(entry: Dict[str, Any], tracking: Dict[str, Any]) -> Dict[str, Any]:
  if not isinstance(entry, dict):
    raise ValueError(f"variant must be a mapping, got {entry!r}")
  unknown = set(entry) - _VARIANT_KEYS
  if unknown:
    raise ValueError(f"variant {entry.get('name')!r}: unknown keys {sorted(unknown)}")
  name = str(entry.get("name", ""))
  if not _VARIANT_NAME.match(name):
    raise ValueError(f"variant name {name!r} must be letters, digits, '-' or '_' (it names a directory)")
  override = entry.get("tracking") or {}
  _check_override(name, override)
  scale = float(entry.get("measurement_noise_scale", 1.0))
  if not scale > 0.0:
    raise ValueError(f"variant {name}: measurement_noise_scale must be > 0")
  return {"name": name, "measurement_noise_scale": scale, "tracking": _merge(tracking, override)}


def build_replay_config(tracker_config: Dict[str, Any], category: str,
                        variants: Optional[Sequence[Dict[str, Any]]] = None,
                        footprint_z: bool = True,
                        split_timestamps: Sequence[str] = (),
                        camera_order: Sequence[str] = ()) -> Dict[str, Any]:
  """replay_config.json content for a Tracker Service config and optional sweep variants.

  ``footprint_z``: publish track z as the footprint base, as the Tracker Service does.
  ``split_timestamps``, ``camera_order``: see the module docstring.

  Raises:
    ValueError: On an invalid or duplicate variant.
  """
  tracking = {key: copy.deepcopy(value)
              for key, value in (tracker_config.get("tracking") or {}).items()
              if key in TRACKING_KEYS}
  resolved: List[Dict[str, Any]] = [_variant(entry, tracking) for entry in (variants or [BASELINE])]
  names = [variant["name"] for variant in resolved]
  if len(set(names)) != len(names):
    raise ValueError(f"variant names must be unique: {names}")
  return {"category": category, "footprint_z": footprint_z,
          "split_timestamps": list(split_timestamps), "camera_order": list(camera_order),
          "variants": resolved}


def sweep_variants(sweep: Any) -> List[Dict[str, Any]]:
  """Variants of a loaded sweep file: ``{variants: [...]}`` or the list itself."""
  variants = sweep.get("variants") if isinstance(sweep, dict) else sweep
  if not isinstance(variants, list) or not variants:
    raise ValueError("sweep must hold a non-empty list of variants")
  return variants
