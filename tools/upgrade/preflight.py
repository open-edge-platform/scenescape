# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Read-only discovery for SceneScape upgrade operations."""

import json
from pathlib import Path
import re
import shlex
import subprocess


STATUS_EXIT_CODES = {
  "ready": 0,
  "failed": 1,
  "action_required": 2,
  "unsupported": 3,
}
SENSITIVE_KEY_PATTERN = re.compile(
  r"(?:auth|credential|password|private|secret|token)", re.IGNORECASE)
DATA_VOLUME_HINTS = (
  "dataset", "db", "media", "migration", "model", "netvlad", "reid", "video")


def resolve_compose_paths(compose_files, deployment_root):
  """Resolve relative Compose paths from their release checkout."""
  root = Path(deployment_root).resolve()
  return [
    path.resolve() if path.is_absolute() else (root / path).resolve()
    for path in (Path(item) for item in compose_files)
  ]


OVERRIDE_BASENAMES = (
  "docker-compose.override.yml",
  "compose.override.yml",
)
DEMO_STACK_MARKER = ".scenescape-demo"


def _demo_compose_files(deployment_root):
  """Parse `-f` paths recorded by `make demo` / `video-source-up`."""
  marker = Path(deployment_root) / DEMO_STACK_MARKER
  if not marker.is_file():
    return []
  raw = marker.read_text(encoding="utf-8").strip()
  # `make demo-mlops-flow` writes a token instead of Compose `-f` paths. Refuse
  # until that stack can be reconstructed; otherwise cutover drops cameras/DLSPS.
  if raw == "mlops-flow":
    raise ValueError(
      "deployment uses make demo-mlops-flow; stop it with "
      "make demo-mlops-flow-close before upgrading, or recreate its Compose "
      "file list explicitly with repeated --compose-file arguments")
  tokens = shlex.split(raw)
  files = []
  index = 0
  while index < len(tokens):
    token = tokens[index]
    if token in ("-f", "--file") and index + 1 < len(tokens):
      files.append(Path(tokens[index + 1]))
      index += 2
    else:
      index += 1
  return files


def expand_compose_files(compose_files, deployment_root):
  """Restore sibling override and demo video-source Compose files.

  Explicit `docker compose -f …` disables automatic `docker-compose.override.yml`
  merging. Cutover also uses `--remove-orphans`, so any video-source services that
  were started via `.scenescape-demo` (see `make video-source-up`) are removed
  unless those Compose files stay in the upgrade file list. Append both when
  present and not already listed.
  """
  root = Path(deployment_root).resolve()
  resolved = resolve_compose_paths(compose_files, root)
  known = {path.resolve() for path in resolved}

  def append_unique(path):
    path = path.resolve()
    if path in known or not path.is_file():
      return
    known.add(path)
    resolved.append(path)

  for compose_file in list(resolved):
    if compose_file.name in ("docker-compose.yml", "compose.yml"):
      for basename in OVERRIDE_BASENAMES:
        append_unique(compose_file.parent / basename)

  for demo_file in _demo_compose_files(root):
    append_unique(root / demo_file if not demo_file.is_absolute() else demo_file)

  return resolved


def redact(value):
  """Recursively redact values stored under sensitive keys."""
  if isinstance(value, dict):
    return {
      key: "<redacted>" if SENSITIVE_KEY_PATTERN.search(key) else redact(item)
      for key, item in value.items()
    }
  if isinstance(value, list):
    return [redact(item) for item in value]
  return value


def load_compatibility(path):
  """Load and minimally validate the upgrade compatibility manifest."""
  manifest = json.loads(Path(path).read_text(encoding="utf-8"))
  if manifest.get("schema_version") != 1:
    raise ValueError("unsupported compatibility manifest schema")
  if not isinstance(manifest.get("transitions"), list):
    raise ValueError("compatibility manifest transitions must be a list")
  strategies = {"committed", "fake_initial", "legacy_runtime"}
  for transition in manifest["transitions"]:
    if not isinstance(transition, dict):
      raise ValueError("compatibility transition must be an object")
    if not all(transition.get(key) for key in ("source", "target", "postgres")):
      raise ValueError("compatibility transition is missing required metadata")
    if transition.get("django_strategy", "committed") not in strategies:
      raise ValueError("compatibility transition has an unsupported Django strategy")
    postgres = transition["postgres"]
    if not isinstance(postgres, dict):
      raise ValueError("compatibility transition has incomplete PostgreSQL metadata")
    if not all(key in postgres for key in ("source", "target", "engine_upgrade")):
      raise ValueError("compatibility transition has incomplete PostgreSQL metadata")
  return manifest


def find_transition(manifest, source_version, target_version):
  """Return the explicitly supported adjacent-version transition, if any."""
  for transition in manifest["transitions"]:
    if (transition.get("source") == source_version and
        transition.get("target") == target_version):
      return transition
  return None


def compose_command(compose_files, profiles, project_directory=None):
  """Build the read-only Compose resolution command."""
  command = ["docker", "compose"]
  if project_directory:
    command.extend(["--project-directory", str(project_directory)])
  for compose_file in compose_files:
    command.extend(["-f", str(compose_file)])
  for profile in profiles:
    command.extend(["--profile", profile])
  command.extend(["config", "--format", "json"])
  return command


def resolve_compose(compose_files, profiles, project_name=None,
                    project_directory=None, runner=subprocess.run):
  """Resolve Compose configuration without changing deployment state."""
  environment = None
  if project_name:
    import os
    environment = os.environ.copy()
    environment["COMPOSE_PROJECT_NAME"] = project_name
  result = runner(
    compose_command(compose_files, profiles, project_directory), check=True,
    capture_output=True,
    env=environment, text=True)
  return json.loads(result.stdout)


def classify_volumes(compose_config):
  """Classify resolved volumes as data-bearing or disposable cache volumes."""
  volumes = []
  for logical_name, definition in sorted(compose_config.get("volumes", {}).items()):
    driver_options = definition.get("driver_opts", {})
    is_tmpfs = driver_options.get("type") == "tmpfs"
    is_data = any(hint in logical_name.lower() for hint in DATA_VOLUME_HINTS)
    volumes.append({
      "logical_name": logical_name,
      "name": definition.get("name", logical_name),
      "classification": "disposable_cache" if is_tmpfs else (
        "data" if is_data else "unclassified"),
    })
  return volumes


def service_inventory(compose_config):
  """Return a stable, redacted service and image inventory."""
  return [
    {"name": name, "image": service.get("image")}
    for name, service in sorted(compose_config.get("services", {}).items())
  ]


def compose_inventory_changes(source_config, target_config):
  """Summarize service and persistent-volume changes between releases."""
  source_services = set(source_config.get("services", {}))
  target_services = set(target_config.get("services", {}))
  source_volumes = {
    item["logical_name"]: item["name"] for item in classify_volumes(source_config)
    if item["classification"] != "disposable_cache"
  }
  target_volumes = {
    item["logical_name"]: item["name"] for item in classify_volumes(target_config)
    if item["classification"] != "disposable_cache"
  }
  shared_volumes = source_volumes.keys() & target_volumes.keys()
  return {
    "services_added": sorted(target_services - source_services),
    "services_removed": sorted(source_services - target_services),
    "volumes_added": sorted(target_volumes.keys() - source_volumes.keys()),
    "volumes_removed": sorted(source_volumes.keys() - target_volumes.keys()),
    "volumes_renamed": [
      {"logical_name": name, "source": source_volumes[name],
       "target": target_volumes[name]}
      for name in sorted(shared_volumes)
      if source_volumes[name] != target_volumes[name]
    ],
  }


def git_inventory(deployment_root, runner=subprocess.run):
  """Read the deployment checkout revision and worktree state.

  Setup-style deploy directories (no `.git`) are valid upgrade sources; report an
  empty inventory instead of failing preflight.
  """
  root = Path(deployment_root)
  try:
    revision = runner(
      ["git", "-C", str(root), "rev-parse", "HEAD"], check=True,
      capture_output=True, text=True).stdout.strip()
    status = runner(
      ["git", "-C", str(root), "status", "--porcelain"], check=True,
      capture_output=True, text=True).stdout.splitlines()
  except (OSError, subprocess.CalledProcessError):
    return {
      "available": False,
      "revision": None,
      "dirty": False,
      "changed_path_count": 0,
    }
  return {
    "available": True,
    "revision": revision,
    "dirty": bool(status),
    "changed_path_count": len(status),
  }


def build_report(source_version, target_version, transition, compose_config,
                 deployment_root, compose_files, profiles, project_name=None,
                 runner=subprocess.run):
  """Build the stable preflight output contract."""
  blockers = []
  warnings = []
  if transition is None:
    blockers.append({
      "code": "unsupported_transition",
      "message": f"No adjacent upgrade path from {source_version} to {target_version}",
    })
  git = git_inventory(deployment_root, runner=runner)
  if git["dirty"]:
    warnings.append({
      "code": "dirty_worktree",
      "message": "Deployment checkout contains uncommitted changes",
    })
  volumes = classify_volumes(compose_config)
  unclassified = [volume["name"] for volume in volumes
                  if volume["classification"] == "unclassified"]
  if unclassified:
    warnings.append({
      "code": "unclassified_volumes",
      "message": "Some volumes require an explicit backup policy",
      "volumes": unclassified,
    })
  status = "unsupported" if transition is None else (
    "action_required" if warnings else "ready")
  return redact({
    "schema_version": 1,
    "operation": "upgrade_preflight",
    "status": status,
    "source_version": source_version,
    "target_version": target_version,
    "transition": transition,
    "deployment": {
      "type": "compose",
      "root": str(Path(deployment_root).resolve()),
      "project_name": project_name or compose_config.get("name"),
      "compose_files": [str(path) for path in compose_files],
      "profiles": profiles,
      "git": git,
      "services": service_inventory(compose_config),
      "volumes": volumes,
    },
    "blockers": blockers,
    "warnings": warnings,
  })
