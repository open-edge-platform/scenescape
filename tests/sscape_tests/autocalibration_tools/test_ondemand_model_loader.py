# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import hashlib

import pytest

PAYLOAD = b"netvlad-model-bytes"

def _fake_download(payload, seen_final=None, final_path=None):
  def download(url, destination, chunk_size=8192):
    if seen_final is not None:
      seen_final.append(final_path.exists())
    destination.write_bytes(payload)
    return True
  return download

class TestEnsureModelExists:

  @pytest.fixture(autouse=True)
  def _expected_checksum(self, loader, monkeypatch):
    monkeypatch.setattr(loader, "EXPECTED_SHA256", hashlib.sha256(PAYLOAD).hexdigest())

  def test_successful_download_publishes_final_file(self, loader, monkeypatch):
    model_path = loader.get_model_path()
    monkeypatch.setattr(loader, "download_file", _fake_download(PAYLOAD))

    assert loader.ensure_model_exists() == model_path
    assert model_path.read_bytes() == PAYLOAD
    assert not model_path.with_name(model_path.name + ".part").exists()

  def test_final_path_absent_while_downloading(self, loader, monkeypatch):
    model_path = loader.get_model_path()
    seen = []
    monkeypatch.setattr(loader, "download_file", _fake_download(PAYLOAD, seen, model_path))

    loader.ensure_model_exists()
    assert seen == [False]

  def test_existing_model_skips_download(self, loader, monkeypatch):
    model_path = loader.get_model_path()
    model_path.write_bytes(PAYLOAD)

    def fail(*args, **kwargs):
      raise AssertionError("download must not be attempted")
    monkeypatch.setattr(loader, "download_file", fail)

    assert loader.ensure_model_exists() == model_path

  def test_download_failure_leaves_no_files(self, loader, monkeypatch):
    model_path = loader.get_model_path()
    partial_path = model_path.with_name(model_path.name + ".part")

    def failing_download(url, destination, chunk_size=8192):
      destination.write_bytes(b"truncated")
      return False
    monkeypatch.setattr(loader, "download_file", failing_download)

    assert loader.ensure_model_exists() is None
    assert not model_path.exists()
    assert not partial_path.exists()

  def test_checksum_mismatch_leaves_no_files(self, loader, monkeypatch):
    model_path = loader.get_model_path()
    partial_path = model_path.with_name(model_path.name + ".part")
    monkeypatch.setattr(loader, "download_file", _fake_download(b"corrupted"))

    assert loader.ensure_model_exists() is None
    assert not model_path.exists()
    assert not partial_path.exists()

class TestCheckModelIntegrity:

  def test_matching_checksum_passes(self, loader, monkeypatch, tmp_path):
    monkeypatch.setattr(loader, "EXPECTED_SHA256", hashlib.sha256(PAYLOAD).hexdigest())
    path = tmp_path / "model.mat"
    path.write_bytes(PAYLOAD)

    assert loader.check_model_integrity(path)
    assert path.exists()

  def test_mismatch_fails_and_deletes_file(self, loader, tmp_path):
    path = tmp_path / "model.mat"
    path.write_bytes(PAYLOAD)

    assert not loader.check_model_integrity(path)
    assert not path.exists()

  def test_missing_file_fails(self, loader, tmp_path):
    assert not loader.check_model_integrity(tmp_path / "missing.mat")
