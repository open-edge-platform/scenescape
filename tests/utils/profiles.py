#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""
Service profile definitions for end-to-end tests.

Each profile encodes the Docker Compose file combination and container
readiness checks that a group of tests requires.
"""

import os
import stat
from dataclasses import dataclass, field

COMPOSE = "tests/compose"
DLS = f"{COMPOSE}/dlstreamer"
HIER = f"{COMPOSE}/hierarchy"
# Mounted only when the host has usable DRM nodes (see resolve_compose_files).
_GPU_DRI_OVERRIDES = (
  ("compose.retail-video", f"{DLS}/compose.gpu-dri-retail.yml"),
  ("compose.queuing-video", f"{DLS}/compose.gpu-dri-queuing.yml"),
)


@dataclass(frozen=True)
class WaitConfig:
  """Readiness configuration for a single container."""
  log_pattern: str = "Container is ready"
  timeout: int = 90


@dataclass(frozen=True)
class ServiceProfile:
  """A named set of compose files + readiness checks for a test group."""
  name: str
  compose_files: tuple[str, ...]
  wait_for: dict[str, WaitConfig] = field(default_factory=dict)
  # One Manager, broker and Scene Controller per role (parent, child1, child2), each on
  # its own host ports.
  multi_instance: bool = False


def _host_has_dri(dri_path="/dev/dri"):
  """True when *dri_path* contains at least one DRM character device.

  WSL and some VMs expose an empty ``/dev/dri`` directory. Docker still fails
  with ``not a device node`` if compose mounts that path, so existence alone
  is not enough.
  """
  if not os.path.isdir(dri_path):
    return False
  try:
    for name in os.listdir(dri_path):
      path = os.path.join(dri_path, name)
      try:
        if stat.S_ISCHR(os.stat(path).st_mode):
          return True
      except OSError:
        continue
  except OSError:
    return False
  return False


def resolve_compose_files(compose_files, dri_path="/dev/dri"):
  """Return compose files, appending GPU DRI overrides when available.

  Docker Compose fails hard if ``devices: [/dev/dri:/dev/dri]`` is declared
  but the host has no usable DRM nodes (missing path, or empty ``/dev/dri``
  on WSL / VMs without GPU passthrough). Keep DRI out of the base video
  compose files and only merge matching per-service overrides when a real
  device node exists so CPU-only hosts can still start video profiles.
  """
  files = list(compose_files)
  includes_tracking_service = any(
    os.path.basename(path).startswith("compose.scene")
    or os.path.basename(path) == "compose.tracker.yml"
    for path in files
  )
  positioning_compose = f"{COMPOSE}/compose.positioning.yml"
  if includes_tracking_service and positioning_compose not in files:
    files.append(positioning_compose)
  if not _host_has_dri(dri_path):
    return tuple(files)
  for marker, override in _GPU_DRI_OVERRIDES:
    if any(marker in path for path in files) and override not in files:
      files.append(override)
  return tuple(files)


# Common wait configs reused across profiles
_QDRANT = WaitConfig(log_pattern=r"Qdrant HTTP listening on 55555")
_PGSERVER = WaitConfig(
  log_pattern="database system is ready to accept connections",
  timeout=300,
)
_BROKER = WaitConfig(log_pattern=r"mosquitto version .* running")
_WEB = WaitConfig()
_SCENE = WaitConfig(log_pattern="Subscribed to")
_AUTOCALIBRATION = WaitConfig(timeout=1200)
_MAPPING = WaitConfig(timeout=600)
# Mapping can take much longer to become ready during the long-run stability
# test (model download/cache warm-up); scope the larger timeout to STABILITY
# only so other mapping-based profiles keep failing fast.
_MAPPING_STABILITY = WaitConfig(timeout=6000)
_ANALYTICS = WaitConfig(log_pattern="Subscribed to")
_CLUSTER_ANALYTICS = WaitConfig(log_pattern="Subscribed to")
_TRACKER = WaitConfig(log_pattern="MQTT connected")


def tracker_variant(profile, name=None, extra_compose_files=()):
  """Return *profile* with the C++ Tracker in place of the Scene Controller.

  The Tracker serves the same scenes on the same topics, so a test written
  against the black-box contract can run on either stack. ``compose.scene.yml``
  is replaced by ``compose.tracker.yml``, the ``scene`` readiness entry is
  replaced by a ``tracker`` entry, and *extra_compose_files* (for example the
  Analytics override that enables hierarchy publishing) are appended.
  """
  scene_compose = f"{COMPOSE}/compose.scene.yml"
  if scene_compose not in profile.compose_files:
    raise ValueError(f"Profile '{profile.name}' has no Scene Controller to replace")
  wait_for = {
    service: readiness
    for service, readiness in profile.wait_for.items()
    if service != "scene"
  }
  wait_for["tracker"] = _TRACKER
  return ServiceProfile(
    name=name or f"{profile.name}_tracker",
    compose_files=tuple(
      path for path in profile.compose_files if path != scene_compose
    ) + (f"{COMPOSE}/compose.tracker.yml", *extra_compose_files),
    wait_for=wait_for,
  )


# ---------------------------------------------------------------------------
# Profiles
# ---------------------------------------------------------------------------

FULL_STACK = ServiceProfile(
  name="full_stack",
  compose_files=(
    f"{DLS}/compose.broker.yml",
    f"{COMPOSE}/compose.ntp.yml",
    f"{COMPOSE}/compose.pgserver.yml",
    f"{COMPOSE}/compose.scene.yml",
    f"{COMPOSE}/compose.web.yml",
    f"{COMPOSE}/compose.analytics.yml",
  ),
  wait_for={
    "pgserver": _PGSERVER,
    "web": _WEB,
    "scene": _SCENE,
    "broker": _BROKER,
    "analytics": _ANALYTICS,
  },
)

FULL_STACK_TRACKER = tracker_variant(FULL_STACK, name="full_stack_tracker")

FULL_STACK_WITH_MAPPING = ServiceProfile(
  name="full_stack_with_mapping",
  compose_files=(
    f"{DLS}/compose.broker.yml",
    f"{COMPOSE}/compose.ntp.yml",
    f"{COMPOSE}/compose.pgserver.yml",
    f"{COMPOSE}/compose.scene.yml",
    f"{COMPOSE}/compose.web.yml",
    f"{COMPOSE}/compose.analytics.yml",
    f"{COMPOSE}/compose.mapping.yml",
  ),
  wait_for={
    "pgserver": _PGSERVER,
    "web": _WEB,
    "scene": _SCENE,
    "broker": _BROKER,
    "mapping": _MAPPING,
  },
)

FULL_STACK_WITH_MAPPING_AND_VIDEO = ServiceProfile(
  name="full_stack_with_mapping_and_video",
  compose_files=(
    f"{DLS}/compose.broker.yml",
    f"{COMPOSE}/compose.ntp.yml",
    f"{COMPOSE}/compose.pgserver.yml",
    f"{DLS}/compose.retail-video.yml",
    f"{COMPOSE}/compose.scene.yml",
    f"{COMPOSE}/compose.web.yml",
    f"{COMPOSE}/compose.analytics.yml",
    f"{COMPOSE}/compose.cams.yml",
    f"{COMPOSE}/compose.mapping.yml",
  ),
  wait_for={
    "pgserver": _PGSERVER,
    "web": _WEB,
    "scene": _SCENE,
    "broker": _BROKER,
    "retail-video": WaitConfig(),
    "mapping": _MAPPING,
  },
)

# Retail video + core stack without mapping (mapanything). Use when tests need
# camera detections but not the mapping service.
FULL_STACK_WITH_RETAIL_VIDEO = ServiceProfile(
  name="full_stack_with_retail_video",
  compose_files=(
    f"{DLS}/compose.broker.yml",
    f"{COMPOSE}/compose.ntp.yml",
    f"{COMPOSE}/compose.pgserver.yml",
    f"{DLS}/compose.retail-video.yml",
    f"{COMPOSE}/compose.scene.yml",
    f"{COMPOSE}/compose.web.yml",
    f"{COMPOSE}/compose.cams.yml",
  ),
  wait_for={
    "pgserver": _PGSERVER,
    "web": _WEB,
    "scene": _SCENE,
    "broker": _BROKER,
    "retail-video": WaitConfig(),
  },
)

FULL_STACK_WITH_VIDEO_AND_RETAIL = ServiceProfile(
  name="full_stack_with_video_and_retail",
  compose_files=(
    f"{DLS}/compose.broker.yml",
    f"{COMPOSE}/compose.ntp.yml",
    f"{COMPOSE}/compose.pgserver.yml",
    f"{DLS}/compose.retail-video.yml",
    f"{DLS}/compose.queuing-video.yml",
    f"{COMPOSE}/compose.scene.yml",
    f"{COMPOSE}/compose.web-default.yml",
    f"{COMPOSE}/compose.cams.yml",
    f"{COMPOSE}/compose.analytics.yml",
  ),
  wait_for={
    "pgserver": _PGSERVER,
    "web": _WEB,
    "queuing-video": WaitConfig(),
    "retail-video": WaitConfig(),
    "scene": _SCENE,
    "analytics": _ANALYTICS,
  },
)

# Queuing cameras run yolo11n-pose; Retail cameras keep the non-pose pipeline.
POSE_VIDEO = ServiceProfile(
  name="pose_video",
  compose_files=FULL_STACK_WITH_VIDEO_AND_RETAIL.compose_files + (
    f"{DLS}/compose.queuing-video-pose.yml",
  ),
  wait_for=FULL_STACK_WITH_VIDEO_AND_RETAIL.wait_for,
)

TRACK_ANNOTATION_CONTROLLER = ServiceProfile(
  name="track_annotation_controller",
  compose_files=FULL_STACK_WITH_VIDEO_AND_RETAIL.compose_files + (
    f"{DLS}/compose.track-annotation.yml",
  ),
  wait_for=FULL_STACK_WITH_VIDEO_AND_RETAIL.wait_for,
)

TRACK_ANNOTATION_TRACKER = tracker_variant(
  TRACK_ANNOTATION_CONTROLLER, name="track_annotation_tracker")

REID_NO_VIDEO = ServiceProfile(
  name="reid_no_video",
  compose_files=(
    f"{DLS}/compose.broker.yml",
    f"{COMPOSE}/compose.ntp.yml",
    f"{COMPOSE}/compose.pgserver.yml",
    f"{COMPOSE}/compose.vdms.yml",
    f"{COMPOSE}/compose.scene-reid.yml",
    f"{COMPOSE}/compose.web-default.yml",
  ),
  wait_for={
    "broker": _BROKER,
    "ntpserv": WaitConfig(),
    "pgserver": _PGSERVER,
    "vdms": WaitConfig(),
    "web": _WEB,
    "scene": _SCENE,
  },
)

REID = ServiceProfile(
  name="reid",
  compose_files=(
    f"{DLS}/compose.broker.yml",
    f"{COMPOSE}/compose.ntp.yml",
    f"{COMPOSE}/compose.pgserver.yml",
    f"{COMPOSE}/compose.vdms.yml",
    f"{DLS}/compose.retail-video-reid.yml",
    f"{DLS}/compose.queuing-video-reid.yml",
    f"{COMPOSE}/compose.scene-reid.yml",
    f"{COMPOSE}/compose.web-default.yml",
    f"{COMPOSE}/compose.cams.yml",
    f"{COMPOSE}/compose.analytics.yml",
  ),
  wait_for={
    "broker": _BROKER,
    "ntpserv": WaitConfig(),
    "pgserver": _PGSERVER,
    "vdms": WaitConfig(),
    "web": _WEB,
    "queuing-video": WaitConfig(),
    "retail-video": WaitConfig(),
    "scene": _SCENE,
  },
)

# ReID controller + vector DB without DLStreamer/GPU video. Used by hierarchy
# enrollment tests that inject camera MQTT detections instead of live streams.
REID_CORE = ServiceProfile(
  name="reid_core",
  compose_files=(
    f"{DLS}/compose.broker.yml",
    f"{COMPOSE}/compose.ntp.yml",
    f"{COMPOSE}/compose.pgserver.yml",
    f"{COMPOSE}/compose.vdms.yml",
    f"{COMPOSE}/compose.scene-reid.yml",
    # Use compose.web.yml (testdb / Demo) so hierarchy helpers can link Demo.
    f"{COMPOSE}/compose.web.yml",
    f"{COMPOSE}/compose.analytics.yml",
  ),
  wait_for={
    "broker": _BROKER,
    "ntpserv": WaitConfig(),
    "pgserver": _PGSERVER,
    "vdms": WaitConfig(),
    "web": _WEB,
    "scene": _SCENE,
    "analytics": _ANALYTICS,
  },
)

REID_QDRANT = ServiceProfile(
  name="reid_qdrant",
  compose_files=(
    f"{DLS}/compose.broker.yml",
    f"{COMPOSE}/compose.ntp.yml",
    f"{COMPOSE}/compose.pgserver.yml",
    f"{COMPOSE}/compose.qdrant.yml",
    f"{DLS}/compose.retail-video-reid.yml",
    f"{DLS}/compose.queuing-video-reid.yml",
    f"{COMPOSE}/compose.scene-reid-qdrant.yml",
    f"{COMPOSE}/compose.web-default.yml",
    f"{COMPOSE}/compose.cams.yml",
  ),
  wait_for={
    "broker": _BROKER,
    "ntpserv": WaitConfig(),
    "pgserver": _PGSERVER,
    "qdrant": _QDRANT,
    "web": _WEB,
    "queuing-video": WaitConfig(),
    "retail-video": WaitConfig(),
    "scene": _SCENE,
  },
)

REID_CORE_QDRANT = ServiceProfile(
  name="reid_core_qdrant",
  compose_files=(
    f"{DLS}/compose.broker.yml",
    f"{COMPOSE}/compose.ntp.yml",
    f"{COMPOSE}/compose.pgserver.yml",
    f"{COMPOSE}/compose.qdrant.yml",
    f"{COMPOSE}/compose.scene-reid-qdrant.yml",
    f"{COMPOSE}/compose.web.yml",
  ),
  wait_for={
    "broker": _BROKER,
    "ntpserv": WaitConfig(),
    "pgserver": _PGSERVER,
    "qdrant": _QDRANT,
    "web": _WEB,
    "scene": _SCENE,
  },
)

_HIER_BASE = (
  f"{HIER}/compose.common.yml",
  f"{HIER}/compose.parent-base.yml",
  f"{HIER}/compose.child1-base.yml",
  f"{HIER}/compose.child2-base.yml",
  f"{HIER}/compose.parent-analytics.yml",
)

_HIER_WAIT = {
  "parent-broker": _BROKER,
  "child1-broker": _BROKER,
  "child2-broker": _BROKER,
  "parent-ntpserv": WaitConfig(),
  "parent-pgserver": _PGSERVER,
  "child1-pgserver": _PGSERVER,
  "child2-pgserver": _PGSERVER,
  "parent-web": _WEB,
  "child1-web": _WEB,
  "child2-web": _WEB,
  "parent-scene": _SCENE,
  "child1-scene": _SCENE,
  "child2-scene": _SCENE,
  "parent-analytics": _ANALYTICS,
}

# All three controllers without ReID and without a vector database: the multi-instance
# profile of the hierarchy tests that are not about ReID. Every instance has its own
# Analytics, since regions, sensors and their catalogs are published by Analytics.
HIER_CONTROLLER = ServiceProfile(
  name="hier_controller",
  compose_files=_HIER_BASE + (
    f"{HIER}/compose.parent-scene.yml",
    f"{HIER}/compose.child1-scene.yml",
    f"{HIER}/compose.child2-scene.yml",
    f"{HIER}/compose.child1-analytics.yml",
    f"{HIER}/compose.child2-analytics.yml",
  ),
  wait_for={
    **_HIER_WAIT,
    "child1-analytics": _ANALYTICS,
    "child2-analytics": _ANALYTICS,
  },
  multi_instance=True,
)

# All three controllers share one VDMS (priority 1).
REID_HIER_SHARED = ServiceProfile(
  name="reid_hier_shared",
  compose_files=_HIER_BASE + (
    f"{HIER}/compose.vdms-shared.yml",
    f"{HIER}/compose.parent-scene-reid.yml",
    f"{HIER}/compose.child1-scene-reid.yml",
    f"{HIER}/compose.child2-scene-reid.yml",
    f"{HIER}/compose.deps-vdms-shared.yml",
  ),
  wait_for={**_HIER_WAIT, "vdms-shared": WaitConfig()},
  multi_instance=True,
)

# Children share VDMS; parent has no ReID (priority 2).
REID_HIER_CHILDREN_ONLY = ServiceProfile(
  name="reid_hier_children_only",
  compose_files=_HIER_BASE + (
    f"{HIER}/compose.vdms-shared.yml",
    f"{HIER}/compose.parent-scene.yml",
    f"{HIER}/compose.child1-scene-reid.yml",
    f"{HIER}/compose.child2-scene-reid.yml",
    f"{HIER}/compose.deps-vdms-shared-children.yml",
  ),
  wait_for={**_HIER_WAIT, "vdms-shared": WaitConfig()},
  multi_instance=True,
)

# Parent has VDMS; children have no ReID (priority 3).
REID_HIER_PARENT_ONLY = ServiceProfile(
  name="reid_hier_parent_only",
  compose_files=_HIER_BASE + (
    f"{HIER}/compose.vdms-shared.yml",
    f"{HIER}/compose.parent-scene-reid.yml",
    f"{HIER}/compose.child1-scene.yml",
    f"{HIER}/compose.child2-scene.yml",
    f"{HIER}/compose.deps-vdms-shared-parent.yml",
  ),
  wait_for={**_HIER_WAIT, "vdms-shared": WaitConfig()},
  multi_instance=True,
)

# Parent+child1 share reid-a; child2 has no ReID (priority 4).
REID_HIER_PARTIAL = ServiceProfile(
  name="reid_hier_partial",
  compose_files=_HIER_BASE + (
    f"{HIER}/compose.vdms-a.yml",
    f"{HIER}/compose.parent-scene-reid.yml",
    f"{HIER}/compose.child1-scene-reid.yml",
    f"{HIER}/compose.child2-scene.yml",
    f"{HIER}/compose.deps-partial.yml",
  ),
  wait_for={**_HIER_WAIT, "vdms-a": WaitConfig()},
  multi_instance=True,
)

# Parent+child1 on reid-a; child2 on reid-b (priority 5 negative).
REID_HIER_SPLIT = ServiceProfile(
  name="reid_hier_split",
  compose_files=_HIER_BASE + (
    f"{HIER}/compose.vdms-a.yml",
    f"{HIER}/compose.vdms-b.yml",
    f"{HIER}/compose.parent-scene-reid.yml",
    f"{HIER}/compose.child1-scene-reid.yml",
    f"{HIER}/compose.child2-scene-reid.yml",
    f"{HIER}/compose.deps-split.yml",
  ),
  wait_for={**_HIER_WAIT, "vdms-a": WaitConfig(), "vdms-b": WaitConfig()},
  multi_instance=True,
)

REID_SEMANTIC = ServiceProfile(
  name="reid_semantic",
  compose_files=(
    f"{DLS}/compose.broker.yml",
    f"{COMPOSE}/compose.ntp.yml",
    f"{COMPOSE}/compose.pgserver.yml",
    f"{COMPOSE}/compose.vdms.yml",
    f"{DLS}/compose.queuing-video-reid-semantic.yml",
    f"{COMPOSE}/compose.scene-reid.yml",
    f"{COMPOSE}/compose.web-default.yml",
    f"{COMPOSE}/compose.cams.yml",
  ),
  wait_for={
    "pgserver": _PGSERVER,
    "web": _WEB,
    "queuing-video": WaitConfig(),
    "scene": _SCENE,
  },
)

REID_SEMANTIC_QDRANT = ServiceProfile(
  name="reid_semantic_qdrant",
  compose_files=(
    f"{DLS}/compose.broker.yml",
    f"{COMPOSE}/compose.ntp.yml",
    f"{COMPOSE}/compose.pgserver.yml",
    f"{COMPOSE}/compose.qdrant.yml",
    f"{DLS}/compose.queuing-video-reid-semantic.yml",
    f"{COMPOSE}/compose.scene-reid-qdrant.yml",
    f"{COMPOSE}/compose.web-default.yml",
    f"{COMPOSE}/compose.cams.yml",
  ),
  wait_for={
    "pgserver": _PGSERVER,
    "web": _WEB,
    "qdrant": _QDRANT,
    "queuing-video": WaitConfig(),
    "scene": _SCENE,
  },
)

FULL_STACK_AUTOCALIBRATION = ServiceProfile(
  name="full_stack_autocalibration",
  compose_files=(
    f"{DLS}/compose.broker.yml",
    f"{COMPOSE}/compose.ntp.yml",
    f"{COMPOSE}/compose.pgserver.yml",
    f"{COMPOSE}/compose.scene.yml",
    f"{COMPOSE}/compose.web-calibration.yml",
    f"{DLS}/compose.queuing-video.yml",
    f"{DLS}/compose.retail-video.yml",
    f"{COMPOSE}/compose.autocalibration.yml",
    f"{COMPOSE}/compose.cams.yml",
    f"{COMPOSE}/compose.analytics.yml",
  ),
  wait_for={
    "pgserver": _PGSERVER,
    "broker": _BROKER,
    "scene": _SCENE,
    "queuing-video": WaitConfig(),
    "retail-video": WaitConfig(),
    "autocalibration": _AUTOCALIBRATION,
    "web": _WEB,
  },
)

SCENE_NO_DB = ServiceProfile(
  name="scene_no_db",
  compose_files=(
    f"{DLS}/compose.broker.yml",
    f"{COMPOSE}/compose.ntp.yml",
    f"{COMPOSE}/compose.scene-no-db.yml",
  ),
  wait_for={
    "scene": _SCENE,
  },
)

PTZ_ENFORCE = ServiceProfile(
  name="ptz_enforce",
  compose_files=(
    f"{DLS}/compose.broker.yml",
    f"{COMPOSE}/compose.ntp.yml",
    f"{COMPOSE}/compose.pgserver.yml",
    f"{COMPOSE}/compose.scene.yml",
    f"{COMPOSE}/compose.scene-ptz.yml",
    f"{COMPOSE}/compose.web.yml",
    f"{COMPOSE}/compose.analytics.yml",
  ),
  wait_for={
    "pgserver": _PGSERVER,
    "web": _WEB,
    "scene": _SCENE,
    "broker": _BROKER,
    "analytics": _ANALYTICS,
  },
)

PTZ_SHADOW = ServiceProfile(
  name="ptz_shadow",
  compose_files=(
    f"{DLS}/compose.broker.yml",
    f"{COMPOSE}/compose.ntp.yml",
    f"{COMPOSE}/compose.pgserver.yml",
    f"{COMPOSE}/compose.scene.yml",
    f"{COMPOSE}/compose.scene-ptz-shadow.yml",
    f"{COMPOSE}/compose.web.yml",
    f"{COMPOSE}/compose.analytics.yml",
  ),
  wait_for={
    "pgserver": _PGSERVER,
    "web": _WEB,
    "scene": _SCENE,
    "broker": _BROKER,
    "analytics": _ANALYTICS,
  },
)

MARKERLESS = ServiceProfile(
  name="markerless",
  compose_files=(
    f"{DLS}/compose.broker.yml",
    f"{COMPOSE}/compose.pgserver.yml",
    f"{COMPOSE}/compose.ntp.yml",
    f"{COMPOSE}/compose.web.yml",
    f"{COMPOSE}/compose.autocalibration.yml",
    # Declares the vol-videos volume that the autocalibration service mounts.
    f"{COMPOSE}/compose.cams.yml",
  ),
  wait_for={
    "pgserver": _PGSERVER,
    "web": _WEB,
    "autocalibration": _AUTOCALIBRATION,
  },
)

INFERENCE_PERF = ServiceProfile(
  name="inference_perf",
  compose_files=(
    f"{DLS}/compose.broker.yml",
    f"{COMPOSE}/compose.ntp.yml",
    f"{COMPOSE}/compose.cams.yml",
    f"{DLS}/compose.retail-video.yml",
  ),
  wait_for={
    "broker": _BROKER,
    "retail-video": WaitConfig(timeout=120),
  },
)

# One DLStreamer camera pipeline that loops a still atag-qcam1 frame. Docker only;
# on Kubernetes test_apriltag_detection_dlstreamer_frame.py deploys the pipeline itself.
DLSTREAMER_STILL_FRAME = ServiceProfile(
  name="dlstreamer_still_frame",
  compose_files=(
    f"{DLS}/compose.broker.yml",
    f"{COMPOSE}/compose.ntp.yml",
    f"{DLS}/compose.still-frame-video.yml",
  ),
  wait_for={
    "broker": _BROKER,
    "still-frame-video": WaitConfig(),
  },
)

FULL_STACK_AUTOCALIBRATION_NO_APRILTAGS = ServiceProfile(
  name="full_stack_autocalibration_no_apriltags",
  compose_files=(
    f"{DLS}/compose.broker.yml",
    f"{COMPOSE}/compose.ntp.yml",
    f"{COMPOSE}/compose.pgserver.yml",
    f"{COMPOSE}/compose.scene.yml",
    f"{COMPOSE}/compose.web-default.yml",
    f"{COMPOSE}/compose.autocalibration.yml",
    f"{COMPOSE}/compose.analytics.yml",
  ),
  wait_for={
    "pgserver": _PGSERVER,
    "broker": _BROKER,
    "scene": _SCENE,
    "autocalibration": _AUTOCALIBRATION,
    "web": _WEB,
  },
)

# Full-stack profile used by the long-run stability test.
STABILITY = ServiceProfile(
  name="stability",
  compose_files=(
    f"{DLS}/compose.broker.yml",
    f"{COMPOSE}/compose.ntp.yml",
    f"{COMPOSE}/compose.pgserver.yml",
    f"{DLS}/compose.retail-video.yml",
    f"{DLS}/compose.queuing-video.yml",
    f"{COMPOSE}/compose.scene.yml",
    f"{COMPOSE}/compose.web-default.yml",
    f"{COMPOSE}/compose.cams.yml",
    f"{COMPOSE}/compose.autocalibration.yml",
    f"{COMPOSE}/compose.mapping.yml",
    f"{COMPOSE}/compose.analytics.yml",
    f"{COMPOSE}/compose.cluster-analytics.yml",
  ),
  wait_for={
    "broker": _BROKER,
    "pgserver": _PGSERVER,
    "web": _WEB,
    "scene": _SCENE,
    "queuing-video": WaitConfig(),
    "retail-video": WaitConfig(),
    "autocalibration": _AUTOCALIBRATION,
    "mapping": _MAPPING_STABILITY,
    "analytics": _ANALYTICS,
    "cluster-analytics": _CLUSTER_ANALYTICS,
  },
)

# Analytics + Manager only (no Scene Controller / Tracker). Used to inject
# Tracker-shaped DATA_SCENE over MQTT and assert Analytics events without
# duplicating Controller tracking coverage in FULL_STACK.
ANALYTICS_MQTT = ServiceProfile(
  name="analytics_mqtt",
  compose_files=(
    f"{DLS}/compose.broker.yml",
    f"{COMPOSE}/compose.ntp.yml",
    f"{COMPOSE}/compose.pgserver.yml",
    f"{COMPOSE}/compose.web.yml",
    f"{COMPOSE}/compose.analytics.yml",
  ),
  wait_for={
    "pgserver": _PGSERVER,
    "web": _WEB,
    "broker": _BROKER,
    "analytics": _ANALYTICS,
  },
)

# Registry: maps profile name -> ServiceProfile for CLI lookup
PROFILE_REGISTRY: dict = {
  p.name: p
  for p in [
    FULL_STACK,
    FULL_STACK_TRACKER,
    FULL_STACK_WITH_MAPPING,
    FULL_STACK_WITH_MAPPING_AND_VIDEO,
    FULL_STACK_WITH_RETAIL_VIDEO,
    FULL_STACK_WITH_VIDEO_AND_RETAIL,
    POSE_VIDEO,
    TRACK_ANNOTATION_CONTROLLER,
    TRACK_ANNOTATION_TRACKER,
    REID,
    REID_CORE,
    REID_QDRANT,
    REID_CORE_QDRANT,
    HIER_CONTROLLER,
    REID_HIER_SHARED,
    REID_HIER_CHILDREN_ONLY,
    REID_HIER_PARENT_ONLY,
    REID_HIER_PARTIAL,
    REID_HIER_SPLIT,
    REID_SEMANTIC,
    REID_SEMANTIC_QDRANT,
    FULL_STACK_AUTOCALIBRATION,
    FULL_STACK_AUTOCALIBRATION_NO_APRILTAGS,
    SCENE_NO_DB,
    PTZ_ENFORCE,
    PTZ_SHADOW,
    MARKERLESS,
    INFERENCE_PERF,
    DLSTREAMER_STILL_FRAME,
    STABILITY,
    ANALYTICS_MQTT,
  ]
}
