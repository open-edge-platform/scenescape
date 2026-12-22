# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests of the variant summary of an observation replay run."""

import math
import shutil
from pathlib import Path

import pandas as pd
import pytest

from replay import summarize_variants

FIXTURE = (Path(__file__).resolve().parents[2] / "visualization" / "tests" / "fixtures"
           / "observation_replay")


@pytest.fixture(name="run_dir")
def fixture_run_dir(tmp_path):
  """A replay run with two copies of the visualization fixture (single camera from 0.41 s)."""
  for name in ("baseline", "q0_1"):
    shutil.copytree(FIXTURE, tmp_path / "scenarios" / summarize_variants.REPLAY_TEST / name)
  return tmp_path


def test_summarizes_every_variant(run_dir):
  table = summarize_variants.summarize_run(run_dir, skip_s=0.0)

  assert list(table.columns) == summarize_variants.COLUMNS
  assert list(table["variant"]) == ["baseline", "q0_1"]
  row = table.iloc[0]
  assert row["tracks"] == 1
  assert 0.407 <= row["single_peak_at_s"] <= 0.671
  assert row["single_peak_m"] > 0.0 and row["multi_rms_m"] > 0.0
  assert math.isnan(row["recovery_s"])  # the fixture ends inside the single-camera interval


def test_recovery_needs_the_error_to_stay_below_the_threshold():
  errors = pd.DataFrame({"t": [1.0, 1.1, 1.2, 1.3, 1.4], "horizontal": [1.0, 0.2, 0.5, 0.2, 0.1]})

  # pylint: disable-next=protected-access
  assert summarize_variants._recovery(errors, 1.0, 0.3) == pytest.approx(0.3)


def test_cli_writes_the_csv(run_dir, capsys):
  assert summarize_variants.main([str(run_dir), "--skip", "0"]) == 0

  assert (run_dir / "variants.csv").is_file()
  assert "single_peak_m" in capsys.readouterr().out
  with pytest.raises(SystemExit):
    summarize_variants.main([str(run_dir / "missing")])
