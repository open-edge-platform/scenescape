# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests for SceneScape backup primitives. NEX-T20001"""

import json
from pathlib import Path
import subprocess

import pytest

from tools.upgrade.backup import PG_READY_TIMEOUT_SECONDS
from tools.upgrade.backup import compose_base
from tools.upgrade.backup import configuration_backup_path
from tools.upgrade.backup import copy_deployment_files
from tools.upgrade.backup import create_backup
from tools.upgrade.backup import persistent_bind_mounts
from tools.upgrade.backup import restore_backup
from tools.upgrade.backup import restore_volume
from tools.upgrade.backup import sha256
from tools.upgrade.backup import verify_backup
from tools.upgrade.backup import wait_for_postgres


def write_backup(tmp_path, content=b"data", artifacts=None):
  artifact = tmp_path / "volumes" / "vol-db.tar.gz"
  artifact.parent.mkdir(parents=True, exist_ok=True)
  artifact.write_bytes(content)
  if artifacts is None:
    artifacts = [{
      "path": "volumes/vol-db.tar.gz",
      "type": "docker_volume",
      "volume_name": "custom_vol-db",
      "sha256": sha256(artifact),
    }]
  manifest = {
    "schema_version": 1,
    "operation_id": "test-operation",
    "deployment_root": str(tmp_path),
    "project_name": "custom",
    "compose_files": [str(tmp_path / "compose.yml")],
    "profiles": [],
    "artifacts": artifacts,
  }
  (tmp_path / "manifest.json").write_text(
    json.dumps(manifest), encoding="utf-8")
  (tmp_path / "compose.yml").write_text("services: {}\n", encoding="utf-8")
  return artifact


def test_compose_base_preserves_custom_inputs():
  assert compose_base(
    [Path("custom.yml")], ["controller", "mapping"], "custom") == [
      "docker", "compose", "--project-name", "custom", "-f", "custom.yml",
      "--profile", "controller", "--profile", "mapping"]


def test_verify_backup_accepts_matching_checksum(tmp_path):
  write_backup(tmp_path)

  manifest = verify_backup(tmp_path)

  assert manifest["operation_id"] == "test-operation"


def test_verify_backup_rejects_checksum_mismatch(tmp_path):
  artifact = write_backup(tmp_path)
  artifact.write_bytes(b"changed")

  with pytest.raises(ValueError, match="checksum mismatch"):
    verify_backup(tmp_path)


def test_verify_backup_rejects_missing_artifact(tmp_path):
  artifact = write_backup(tmp_path)
  artifact.unlink()

  with pytest.raises(ValueError, match="artifact is missing"):
    verify_backup(tmp_path)


def test_verify_backup_rejects_empty_artifact_list(tmp_path):
  write_backup(tmp_path, artifacts=[])

  with pytest.raises(ValueError, match="no artifacts"):
    verify_backup(tmp_path)


def test_verify_backup_rejects_structurally_invalid_artifact(tmp_path):
  write_backup(tmp_path, artifacts=[{"path": "volumes/vol-db.tar.gz"}])

  with pytest.raises(ValueError, match="missing required fields"):
    verify_backup(tmp_path)


def test_verify_backup_rejects_path_traversal(tmp_path):
  outside = tmp_path.parent / "outside.tar.gz"
  outside.write_bytes(b"data")
  write_backup(tmp_path, artifacts=[{
    "path": f"../{outside.name}",
    "type": "deployment_file",
    "sha256": sha256(outside),
  }])

  with pytest.raises(ValueError, match="escapes backup directory"):
    verify_backup(tmp_path)


def test_restore_volume_mounts_archive_at_fixed_path(tmp_path, monkeypatch):
  archive = tmp_path / "evil; rm -rf root.tar.gz"
  archive.write_bytes(b"data")
  commands = []

  def runner(command, **_kwargs):
    commands.append(command)
    return type("Result", (), {"returncode": 0})()

  monkeypatch.setattr("tools.upgrade.backup.volume_is_empty", lambda *_a, **_k: True)
  restore_volume("custom_vol-db", archive, overwrite=True, runner=runner)

  docker_run = commands[-1]
  assert f"{archive}:/backup/archive.tar.gz:ro" in docker_run
  shell_command = docker_run[docker_run.index("-c") + 1]
  assert shell_command.endswith("tar xzpf /backup/archive.tar.gz -C /volume")
  assert "evil" not in shell_command


def test_configuration_backup_avoids_basename_collisions(tmp_path):
  root = tmp_path / "deploy"
  (root / "a").mkdir(parents=True)
  (root / "b").mkdir()
  first = root / "a" / "compose.yml"
  second = root / "b" / "compose.yml"
  outside = tmp_path / "outside" / "compose.yml"
  other = tmp_path / "other" / "compose.yml"
  outside.parent.mkdir()
  other.parent.mkdir()
  for path, body in ((first, "one"), (second, "two"), (outside, "three"),
                     (other, "four")):
    path.write_text(body, encoding="utf-8")
  config_dir = tmp_path / "configuration"
  config_dir.mkdir()
  used_paths = set()

  destinations = [
    configuration_backup_path(config_dir, path, root, used_paths)
    for path in (first, second, outside, other)
  ]

  assert [path.relative_to(config_dir).as_posix() for path in destinations] == [
    "a/compose.yml", "b/compose.yml", "compose.yml", "compose-2.yml"]


def test_copy_deployment_files_keeps_distinct_compose_inputs(tmp_path):
  root = tmp_path / "deploy"
  (root / "overlays").mkdir(parents=True)
  base = root / "compose.yml"
  overlay = root / "overlays" / "compose.yml"
  base.write_text("base", encoding="utf-8")
  overlay.write_text("overlay", encoding="utf-8")
  secrets = root / "secrets"
  secrets.mkdir()
  (secrets / "token").write_text("secret", encoding="utf-8")

  copied = copy_deployment_files(root, [base, overlay], secrets, tmp_path / "out")

  texts = {
    path.relative_to(tmp_path / "out").as_posix(): path.read_text(encoding="utf-8")
    for path in copied if "secrets" not in path.parts
  }
  assert texts["configuration/compose.yml"] == "base"
  assert texts["configuration/overlays/compose.yml"] == "overlay"


def test_persistent_bind_mounts_fail_closed_for_data_paths():
  mounts = persistent_bind_mounts({
    "services": {
      "web": {
        "volumes": [
          "./media:/home/scenescape/media",
          "/opt/models:/models:ro",
          "./secrets:/run/secrets:ro",
          "vol-db:/var/lib/postgresql/data",
        ]
      }
    }
  })

  assert [(item["source"], item["target"]) for item in mounts] == [
    ("./media", "/home/scenescape/media"),
    ("/opt/models", "/models"),
  ]


def test_create_backup_refuses_data_bind_mounts(tmp_path):
  with pytest.raises(ValueError, match="persistent bind mounts"):
    create_backup(
      {"name": "custom", "services": {
        "web": {"volumes": ["./media:/data/media"]}}, "volumes": {}},
      tmp_path, [tmp_path / "compose.yml"], [], tmp_path / "secrets", tmp_path)


def test_wait_for_postgres_bounds_readiness_loop():
  commands = []

  def runner(command, **_kwargs):
    commands.append(command)
    return type("Result", (), {"returncode": 0})()

  wait_for_postgres(["docker", "compose"], runner=runner, timeout_seconds=30)

  script = commands[0][commands[0].index("-c") + 1]
  assert "pg_isready" in script
  assert "30" in script
  assert "timed out waiting for PostgreSQL" in script


def test_create_backup_quiesces_before_dump(tmp_path, monkeypatch):
  compose_file = tmp_path / "compose.yml"
  compose_file.write_text("services: {}\n", encoding="utf-8")
  secrets = tmp_path / "secrets"
  secrets.mkdir()
  commands = []

  def runner(command, **kwargs):
    commands.append(list(command))
    if "pg_dump" in command:
      stdout = kwargs.get("stdout")
      if stdout is not None:
        stdout.write(b"dump")
    return type("Result", (), {"returncode": 0, "stdout": ""})()

  monkeypatch.setattr("tools.upgrade.backup.archive_volume",
                      lambda *_a, **_k: None)
  monkeypatch.setattr("tools.upgrade.backup.classify_volumes", lambda _config: [])
  monkeypatch.setattr("tools.upgrade.backup.sha256", lambda _path: "digest")

  backup_dir, manifest = create_backup(
    {"name": "custom", "services": {}, "volumes": {}},
    tmp_path, [compose_file], [], secrets, tmp_path / "backups",
    leave_stopped=True, runner=runner)

  assert commands[0][-1] == "stop"
  assert commands[1][-3:] == ["up", "-d", "pgserver"]
  ready = next(command for command in commands if "pg_isready" in " ".join(command))
  assert str(PG_READY_TIMEOUT_SECONDS) in ready[ready.index("-c") + 1]
  dump_index = next(index for index, command in enumerate(commands)
                    if "pg_dump" in command)
  down_index = next(index for index, command in enumerate(commands)
                    if command[-2:] == ["down", "--remove-orphans"])
  assert dump_index < down_index
  assert not any(command[-2:] == ["up", "-d"] for command in commands[down_index:])
  assert manifest["artifacts"]
  assert backup_dir.is_dir()


def test_create_backup_restarts_stack_after_quiesce_failure(tmp_path):
  compose_file = tmp_path / "compose.yml"
  compose_file.write_text("services: {}\n", encoding="utf-8")
  secrets = tmp_path / "secrets"
  secrets.mkdir()
  commands = []

  def runner(command, **_kwargs):
    commands.append(list(command))
    if command[-1] == "stop":
      return type("Result", (), {"returncode": 0})()
    if command[-3:] == ["up", "-d", "pgserver"]:
      raise subprocess.CalledProcessError(1, command)
    if command[-2:] == ["up", "-d"]:
      return type("Result", (), {"returncode": 0})()
    raise AssertionError(f"unexpected command: {command}")

  with pytest.raises(subprocess.CalledProcessError):
    create_backup(
      {"name": "custom", "services": {}, "volumes": {}},
      tmp_path, [compose_file], [], secrets, tmp_path / "backups",
      leave_stopped=False, runner=runner)

  assert commands[0][-1] == "stop"
  assert commands[1][-3:] == ["up", "-d", "pgserver"]
  assert commands[-1][-2:] == ["up", "-d"]


def test_restore_stops_all_project_containers(tmp_path, monkeypatch):
  artifact = write_backup(tmp_path)
  calls = []

  def fake_restore(volume_name, archive, overwrite=False, runner=None):
    calls.append(("restore", volume_name, archive, overwrite))

  def runner(command, **_kwargs):
    calls.append(("run", command))
    if command[:2] == ["docker", "ps"]:
      return type("Result", (), {"returncode": 0, "stdout": "abc\ndef\n"})()
    return type("Result", (), {"returncode": 0, "stdout": ""})()

  monkeypatch.setattr("tools.upgrade.backup.restore_volume", fake_restore)

  restored = restore_backup(
    tmp_path, overwrite=True, runner=runner,
    compose_stacks=[
      {"compose_files": [str(tmp_path / "target.yml")], "profiles": [],
       "project_name": "custom", "root": str(tmp_path)},
      {"compose_files": [str(tmp_path / "compose.yml")], "profiles": [],
       "project_name": "custom", "root": str(tmp_path)},
    ],
    project_name="custom")

  assert restored == ["custom_vol-db"]
  run_commands = [command for kind, *rest in calls if kind == "run"
                  for command in rest[:1]]
  downs = [command for command in run_commands
           if command[-2:] == ["down", "--remove-orphans"]]
  assert len(downs) == 2
  assert any(command[:2] == ["docker", "ps"] for command in run_commands)
  assert ["docker", "stop", "--time", "30", "abc", "def"] in run_commands
  assert calls[-1][:3] == ("restore", "custom_vol-db", artifact)
