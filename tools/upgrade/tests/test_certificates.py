# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests for safe SceneScape certificate renewal. NEX-T20003"""

from pathlib import Path
from subprocess import CompletedProcess

import pytest

from tools.upgrade.certificates import CERTIFICATE_FILES
from tools.upgrade.certificates import PRIVATE_KEY_FILES
from tools.upgrade.certificates import certificate_status
from tools.upgrade.certificates import renew_certificates
from tools.upgrade.certificates import replace_trust_set
from tools.upgrade.certificates import restore_trust_set


def test_certificate_status_reports_expiring_and_missing_files(tmp_path):
  certs_dir = tmp_path / "certs"
  certs_dir.mkdir()
  for filename in CERTIFICATE_FILES:
    if filename == "scenescape-mapping.crt":
      continue
    (certs_dir / filename).write_text("certificate", encoding="utf-8")
  for filename in PRIVATE_KEY_FILES:
    (certs_dir / filename).write_text("key", encoding="utf-8")
  (tmp_path / "ca").mkdir()
  (tmp_path / "ca" / "scenescape-ca.key").write_text("ca", encoding="utf-8")

  def fake_run(command, **_kwargs):
    return CompletedProcess(command, 1 if command[-1].endswith("web.crt") else 0)

  report = certificate_status(tmp_path, minimum_valid_days=14, runner=fake_run)

  statuses = {item["name"]: item["status"] for item in report["certificates"]}
  assert report["status"] == "action_required"
  assert statuses["scenescape-web.crt"] == "renewal_required"
  assert statuses["scenescape-mapping.crt"] == "missing"
  assert "scenescape-observation-processor.crt" in statuses
  assert "scenescape-observation-processor.key" in statuses


def test_certificate_status_requires_private_keys(tmp_path):
  certs_dir = tmp_path / "certs"
  certs_dir.mkdir()
  for filename in CERTIFICATE_FILES:
    (certs_dir / filename).write_text("certificate", encoding="utf-8")
  (tmp_path / "ca").mkdir()
  (tmp_path / "ca" / "scenescape-ca.key").write_text("ca", encoding="utf-8")

  def fake_run(command, **_kwargs):
    return CompletedProcess(command, 0)

  report = certificate_status(tmp_path, runner=fake_run)

  statuses = {item["name"]: item["status"] for item in report["certificates"]}
  assert report["status"] == "action_required"
  assert statuses["scenescape-web.key"] == "missing"
  assert statuses["ca/scenescape-ca.key"] == "valid"


def test_certificate_status_rejects_empty_private_keys(tmp_path):
  certs_dir = tmp_path / "certs"
  certs_dir.mkdir()
  for filename in CERTIFICATE_FILES:
    (certs_dir / filename).write_text("certificate", encoding="utf-8")
  for filename in PRIVATE_KEY_FILES:
    (certs_dir / filename).write_bytes(b"")
  (tmp_path / "ca").mkdir()
  (tmp_path / "ca" / "scenescape-ca.key").write_bytes(b"")

  def fake_run(command, **_kwargs):
    return CompletedProcess(command, 0)

  report = certificate_status(tmp_path, runner=fake_run)

  statuses = {item["name"]: item["status"] for item in report["certificates"]}
  assert report["status"] == "action_required"
  assert statuses["scenescape-web.key"] == "missing"
  assert statuses["ca/scenescape-ca.key"] == "missing"


def test_replace_trust_set_preserves_non_tls_secrets(tmp_path):
  secrets_dir = tmp_path / "secrets"
  staged_dir = tmp_path / "staged"
  backup_dir = tmp_path / "backup"
  for root, value in ((secrets_dir, "old"), (staged_dir, "new")):
    (root / "certs").mkdir(parents=True)
    (root / "ca").mkdir()
    (root / "certs" / "certificate").write_text(value, encoding="utf-8")
    (root / "ca" / "key").write_text(value, encoding="utf-8")
  (secrets_dir / "controller.auth").write_text("unchanged", encoding="utf-8")
  (secrets_dir / "django").mkdir()
  (secrets_dir / "django" / "secrets.py").write_text("unchanged", encoding="utf-8")

  replace_trust_set(secrets_dir, staged_dir, backup_dir)

  assert (secrets_dir / "certs" / "certificate").read_text() == "new"
  assert (backup_dir / "certs" / "certificate").read_text() == "old"
  assert (secrets_dir / "controller.auth").read_text() == "unchanged"
  assert (secrets_dir / "django" / "secrets.py").read_text() == "unchanged"


def test_replace_trust_set_rolls_back_if_installation_fails(tmp_path):
  secrets_dir = tmp_path / "secrets"
  staged_dir = tmp_path / "staged"
  for name in ("certs", "ca"):
    (secrets_dir / name).mkdir(parents=True)
    (secrets_dir / name / "value").write_text("old", encoding="utf-8")
  (staged_dir / "certs").mkdir(parents=True)
  (staged_dir / "certs" / "value").write_text("new", encoding="utf-8")

  with pytest.raises(FileNotFoundError):
    replace_trust_set(secrets_dir, staged_dir, tmp_path / "backup")

  assert (secrets_dir / "certs" / "value").read_text() == "old"
  assert (secrets_dir / "ca" / "value").read_text() == "old"


def test_certificate_status_rejects_negative_threshold(tmp_path):
  with pytest.raises(ValueError, match="cannot be negative"):
    certificate_status(tmp_path, minimum_valid_days=-1)


def test_restore_trust_set_copies_previous_certificates(tmp_path):
  secrets_dir = tmp_path / "secrets"
  backup_dir = tmp_path / "backup"
  for root, value in ((secrets_dir, "new"), (backup_dir, "old")):
    (root / "certs").mkdir(parents=True)
    (root / "ca").mkdir()
    (root / "certs" / "certificate").write_text(value, encoding="utf-8")
    (root / "ca" / "key").write_text(value, encoding="utf-8")

  restore_trust_set(secrets_dir, backup_dir)

  assert (secrets_dir / "certs" / "certificate").read_text() == "old"
  assert (backup_dir / "certs" / "certificate").read_text() == "old"


def test_renew_rolls_back_trust_set_when_activation_fails(tmp_path, monkeypatch):
  secrets_dir = tmp_path / "secrets"
  for name in ("certs", "ca"):
    (secrets_dir / name).mkdir(parents=True)
    (secrets_dir / name / "value").write_text("old", encoding="utf-8")
  compose_calls = []

  def fake_generate(repository_root, destination, *_args, **_kwargs):
    for name in ("certs", "ca"):
      (destination / name).mkdir(parents=True)
      (destination / name / "value").write_text("new", encoding="utf-8")
    for filename in CERTIFICATE_FILES:
      (destination / "certs" / filename).write_text("certificate", encoding="utf-8")
    for filename in PRIVATE_KEY_FILES:
      (destination / "certs" / filename).write_text("key", encoding="utf-8")
    (destination / "ca" / "scenescape-ca.key").write_text("ca", encoding="utf-8")

  monkeypatch.setattr(
    "tools.upgrade.certificates.generate_certificates", fake_generate)
  monkeypatch.setattr(
    "tools.upgrade.certificates.validate_trust_set", lambda *_a, **_k: None)

  def runner(command, **_kwargs):
    compose_calls.append(command)
    raise RuntimeError("compose activation failed")

  with pytest.raises(RuntimeError, match="compose activation failed"):
    renew_certificates(
      tmp_path, secrets_dir, [tmp_path / "compose.yml"], ["controller"],
      "custom", tmp_path / "out", "example.test", {}, runner=runner)

  assert (secrets_dir / "certs" / "value").read_text() == "old"
  assert any("--project-directory" in command for command in compose_calls)
  assert str(tmp_path) in compose_calls[0]
  # Activation, recreate-after-restore, then stop into a recovery state.
  assert len(compose_calls) >= 3
  assert compose_calls[-1][-1] == "stop"
