# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the Apply all GLBs switch in js/geospatial/apply-all-glbs.js.

The switch PUTs the requested state, reloads on success, and on any failure reverts the
checkbox and shows the server message. Its state is server-side, so nothing is kept in
browser storage.
"""

from pathlib import Path

import pytest

from tests.utils.node_harness import run_node

_HARNESS = Path(__file__).resolve().parent / "apply_all_harness.js"
_SCRIPT = (
  Path(__file__).resolve().parents[3]
  / "manager" / "src" / "manager" / "static" / "js" / "geospatial" / "apply-all-glbs.js"
)
_URL = "/api/v1/scene/1/geospatial-glbs/apply-all"


def run_switch(checked, click, response=None, csrf="tok"):
  """Click the switch in a fake page; returns the sent requests and the final page state."""
  scenario = {
    "url": _URL,
    "checked": checked,
    "click": click,
    "response": response or {"status": 200, "body": {"glb_apply_all": click}},
    "csrf": csrf,
  }
  out = run_node(_HARNESS, scenario)
  assert "unexpected" not in out, out.get("unexpected")
  return out


@pytest.mark.usefixtures("node_runtime")
class TestApplyAllGlbsSwitch:
  """The switch sends the new state and reconciles the page with the server result."""

  @pytest.mark.parametrize("checked, click, body", [
    (False, True, '{"apply":true}'),
    (True, False, '{"apply":false}'),
  ], ids=["on", "off"])
  def test_switch_sends_put_and_reloads(self, checked, click, body):
    """One PUT with the requested state and the CSRF header; the switch is locked while sending; then reload."""
    out = run_switch(checked=checked, click=click)

    assert out["sent"] == [{
      "url": _URL,
      "method": "PUT",
      "headers": {"X-CSRFToken": "tok", "Content-Type": "application/json"},
      "body": body,
      "toggleDisabledWhileSending": True,
    }]
    assert out["reloads"] == 1
    assert out["alerts"] == []
    assert out["checked"] is click
    assert out["disabled"] is False

  @pytest.mark.parametrize("checked, click, response, csrf, message, sent", [
    # Server rejection: the switch reverts and the server message is shown.
    (False, True, {"status": 400, "body": {"error": "Scene has no base map"}}, "tok", "Scene has no base map", 1),
    # Failed turn OFF: the switch is restored to ON.
    (True, False, {"status": 500, "body": {}}, "tok", "Request failed (500)", 1),
    # No silent failure: a dropped connection reverts the switch and is reported.
    (False, True, {"networkError": "Failed to fetch"}, "tok", "Failed to fetch", 1),
    # Without a CSRF token the PUT is not sent at all.
    (False, True, None, None, "CSRF token not found", 0),
  ], ids=["rejected-on", "failed-off", "network", "no-csrf"])
  def test_failure_reverts_switch_and_shows_message(self, checked, click, response, csrf, message, sent):
    """Any failure reverts the switch to its previous state, shows the message and does not reload."""
    out = run_switch(checked=checked, click=click, response=response, csrf=csrf)

    assert len(out["sent"]) == sent
    assert out["checked"] is checked
    assert out["alerts"] == [f"Apply all GLBs failed: {message}"]
    assert out["reloads"] == 0
    assert out["disabled"] is False

  def test_script_keeps_no_browser_state(self):
    """The switch is not persisted in the browser; the stored server value is the only state."""
    source = _SCRIPT.read_text()
    assert "localStorage" not in source
    assert "sessionStorage" not in source
