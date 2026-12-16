# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests for SceneScape upgrade preflight. NEX-T20000"""

import json
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from tools.upgrade.compose_make_args import combined_compose_raw
from tools.upgrade.compose_make_args import translate
from tools.upgrade.preflight import build_report
from tools.upgrade.preflight import classify_volumes
from tools.upgrade.preflight import compose_command
from tools.upgrade.preflight import compose_inventory_changes
from tools.upgrade.preflight import expand_compose_files
from tools.upgrade.preflight import find_transition
from tools.upgrade.preflight import git_inventory
from tools.upgrade.preflight import load_compatibility
from tools.upgrade.preflight import redact
from tools.upgrade.preflight import resolve_compose_paths


def test_load_and_find_explicit_transition(tmp_path):
  manifest_path = tmp_path / "compatibility.json"
  transition = {
    "source": "1.0", "target": "1.1", "django_strategy": "committed",
    "django_migrations": [],
    "postgres": {"source": "15", "target": "15", "engine_upgrade": False},
    "rollback": "restore_backup",
  }
  manifest_path.write_text(json.dumps({
    "schema_version": 1,
    "transitions": [transition],
  }), encoding="utf-8")

  manifest = load_compatibility(manifest_path)

  assert find_transition(manifest, "1.0", "1.1") == transition
  assert find_transition(manifest, "1.0", "2.0") is None


def test_rejects_unknown_manifest_schema(tmp_path):
  manifest_path = tmp_path / "compatibility.json"
  manifest_path.write_text(
    '{"schema_version": 2, "transitions": []}', encoding="utf-8")

  with pytest.raises(ValueError, match="unsupported compatibility"):
    load_compatibility(manifest_path)


def test_rejects_unknown_migration_strategy(tmp_path):
  manifest_path = tmp_path / "compatibility.json"
  manifest_path.write_text(json.dumps({
    "schema_version": 1,
    "transitions": [{
      "source": "1.0", "target": "1.1", "django_strategy": "improvise",
      "postgres": {"source": "15", "target": "15", "engine_upgrade": False},
    }],
  }), encoding="utf-8")

  with pytest.raises(ValueError, match="unsupported Django strategy"):
    load_compatibility(manifest_path)


def test_rejects_non_object_transition_entries(tmp_path):
  manifest_path = tmp_path / "compatibility.json"
  manifest_path.write_text(json.dumps({
    "schema_version": 1,
    "transitions": [None, "broken"],
  }), encoding="utf-8")

  with pytest.raises(ValueError, match="must be an object"):
    load_compatibility(manifest_path)


def test_compose_command_preserves_files_and_profiles():
  assert compose_command([Path("base.yml"), Path("reid.yml")], ["controller"]) == [
    "docker", "compose", "-f", "base.yml", "-f", "reid.yml",
    "--profile", "controller", "config", "--format", "json"]


def test_compose_command_uses_release_project_directory():
  assert compose_command(
    [Path("release/compose.yml")], [], Path("release")) == [
      "docker", "compose", "--project-directory", "release",
      "-f", "release/compose.yml", "config", "--format", "json"]


def test_relative_compose_paths_resolve_from_release_root(tmp_path):
  assert resolve_compose_paths(
    [Path("compose.yml"), tmp_path / "absolute.yml"], tmp_path) == [
      tmp_path / "compose.yml", tmp_path / "absolute.yml"]


def test_expand_compose_files_appends_override_and_demo_video_sources(tmp_path):
  base = tmp_path / "docker-compose.yml"
  override = tmp_path / "docker-compose.override.yml"
  retail = tmp_path / "compose.retail-video.yml"
  queuing = tmp_path / "compose.queuing-video.yml"
  for path in (base, override, retail, queuing):
    path.write_text("services: {}\n", encoding="utf-8")
  (tmp_path / ".scenescape-demo").write_text(
    f"-f {retail.name} -f {queuing.name}\n", encoding="utf-8")

  expanded = expand_compose_files([Path("docker-compose.yml")], tmp_path)

  assert expanded == [base.resolve(), override.resolve(),
                      retail.resolve(), queuing.resolve()]


def test_expand_compose_files_does_not_duplicate_explicit_override(tmp_path):
  base = tmp_path / "docker-compose.yml"
  override = tmp_path / "docker-compose.override.yml"
  base.write_text("services: {}\n", encoding="utf-8")
  override.write_text("services: {}\n", encoding="utf-8")

  expanded = expand_compose_files(
    [Path("docker-compose.yml"), Path("docker-compose.override.yml")], tmp_path)

  assert expanded == [base.resolve(), override.resolve()]


def test_compose_make_args_includes_demo_video_source_files(tmp_path):
  (tmp_path / ".scenescape-profile").write_text(
    "--profile controller\n", encoding="utf-8")
  (tmp_path / ".scenescape-demo").write_text(
    "-f sample_data/demo_scenes/Queuing/compose.queuing-video.yml\n",
    encoding="utf-8")

  raw = combined_compose_raw(
    tmp_path / ".scenescape-profile", demo_path=tmp_path / ".scenescape-demo")
  assert translate(raw) == [
    "--profile", "controller",
    "--compose-file",
    "sample_data/demo_scenes/Queuing/compose.queuing-video.yml",
  ]


def test_compose_make_args_treats_dash_p_as_project_name():
  assert translate("-p custom --profile controller -f compose.yml") == [
    "--project-name", "custom",
    "--profile", "controller",
    "--compose-file", "compose.yml",
  ]


def test_compose_make_args_rejects_mlops_flow_marker(tmp_path):
  (tmp_path / ".scenescape-demo").write_text("mlops-flow\n", encoding="utf-8")

  with pytest.raises(ValueError, match="demo-mlops-flow"):
    combined_compose_raw(
      tmp_path / ".scenescape-profile", demo_path=tmp_path / ".scenescape-demo")


def test_reports_service_and_persistent_volume_changes():
  changes = compose_inventory_changes(
    {"services": {"web": {}, "vdms": {}},
     "volumes": {"vol-db": {"name": "factory_db"},
                 "vol-reid": {"name": "factory_vdms"}}},
    {"services": {"web": {}, "qdrant": {}},
     "volumes": {"vol-db": {"name": "factory_db"},
                 "vol-reid": {"name": "factory_qdrant"},
                 "vol-media": {"name": "factory_media"}}})

  assert changes == {
    "services_added": ["qdrant"],
    "services_removed": ["vdms"],
    "volumes_added": ["vol-media"],
    "volumes_removed": [],
    "volumes_renamed": [{
      "logical_name": "vol-reid", "source": "factory_vdms",
      "target": "factory_qdrant",
    }],
  }


def test_classifies_data_and_tmpfs_volumes():
  volumes = classify_volumes({"volumes": {
    "vol-db": {"name": "custom_vol-db"},
    "scratch": {"name": "custom_scratch"},
    "vol-model-cache": {
      "name": "custom_cache", "driver_opts": {"type": "tmpfs"}},
  }})

  assert volumes == [
    {"logical_name": "scratch", "name": "custom_scratch",
     "classification": "unclassified"},
    {"logical_name": "vol-db", "name": "custom_vol-db", "classification": "data"},
    {"logical_name": "vol-model-cache", "name": "custom_cache",
     "classification": "disposable_cache"},
  ]


def test_redacts_nested_sensitive_values():
  value = {
    "password": "visible-no-more",
    "environment": {"API_TOKEN": "token", "MODE": "safe"},
    "items": [{"client_auth": "credential"}],
  }

  assert redact(value) == {
    "password": "<redacted>",
    "environment": {"API_TOKEN": "<redacted>", "MODE": "safe"},
    "items": [{"client_auth": "<redacted>"}],
  }


def test_report_fails_closed_for_unsupported_transition(tmp_path):
  responses = iter([
    CompletedProcess([], 0, stdout="abc123\n", stderr=""),
    CompletedProcess([], 0, stdout=" M local-change\n", stderr=""),
  ])

  def runner(*_args, **_kwargs):
    return next(responses)

  report = build_report(
    "1.0", "2.0", None,
    {"name": "custom", "services": {}, "volumes": {"vol-db": {}}},
    tmp_path, [tmp_path / "compose.yml"], ["controller"], runner=runner)

  assert report["status"] == "unsupported"
  assert report["blockers"][0]["code"] == "unsupported_transition"
  assert report["deployment"]["git"]["dirty"] is True


def test_git_inventory_tolerates_setup_deploy_without_git(tmp_path):
  inventory = git_inventory(tmp_path)

  assert inventory["available"] is False
  assert inventory["revision"] is None
  assert inventory["dirty"] is False
  assert inventory["changed_path_count"] == 0
