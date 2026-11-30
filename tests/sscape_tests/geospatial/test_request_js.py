# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the shared requestJson helper in js/request.js."""

from pathlib import Path

import pytest

from tests.utils.node_harness import run_node

_HARNESS = Path(__file__).resolve().parent / "request_harness.js"


def run_request(url="/api/x", options=None, response=None, csrf="tok"):
  """Run requestJson against a fake fetch; returns {result|error, sent}."""
  scenario = {
    "url": url,
    "options": options or {},
    "response": response or {"status": 200, "body": {"ok": True}},
    "csrf": csrf,
  }
  return run_node(_HARNESS, scenario)


@pytest.mark.usefixtures("node_runtime")
class TestRequestJson:
  """requestJson sends the CSRF header, encodes the body and normalises errors."""

  @pytest.mark.parametrize("options, csrf, headers", [
    ({"method": "POST", "body": {"a": 1}}, "tok",
     {"X-CSRFToken": "tok", "Content-Type": "application/json"}),
    ({"method": "POST", "body": "<FormData>"}, "tok", {"X-CSRFToken": "tok"}),
    ({"csrfToken": "cookie", "headers": {"Accept": "application/json"}}, "tok",
     {"X-CSRFToken": "cookie", "Accept": "application/json"}),
    ({"csrfToken": None}, "tok", {}),
    ({}, None, {}),
  ], ids=["json-body", "form-data", "explicit-token", "null-token", "no-page-token"])
  def test_csrf_and_content_type_headers(self, options, csrf, headers):
    """An explicit token overrides the page token; null omits it; a JSON body adds its content type."""
    out = run_request(options=options, csrf=csrf)
    assert out["result"] == {"ok": True}
    assert out["sent"][0]["headers"] == headers

  @pytest.mark.parametrize("body, sent", [({"a": 1}, '{"a":1}'), ("<FormData>", "<FormData>")],
                           ids=["json", "form-data"])
  def test_body_is_json_encoded_unless_it_is_form_data(self, body, sent):
    out = run_request(options={"method": "POST", "body": body})
    assert out["sent"][0]["url"] == "/api/x"
    assert out["sent"][0]["method"] == "POST"
    assert out["sent"][0]["body"] == sent

  def test_require_csrf_rejects_before_sending(self):
    """requireCsrf fails fast when no token is available."""
    out = run_request(csrf=None, options={"requireCsrf": True})
    assert out["error"]["message"] == "CSRF token not found"
    assert out["sent"] == []

  @pytest.mark.parametrize("response", [{"status": 204}, {"status": 200, "nonJson": True}],
                           ids=["no-content", "non-json"])
  def test_success_without_json_body_resolves_to_empty_object(self, response):
    assert run_request(response=response)["result"] == {}

  @pytest.mark.parametrize("options, response, expected", [
    ({}, {"status": 409, "body": {"error": "bad anchor", "glb_applied": True}},
     {"message": "bad anchor", "status": 409, "data": {"error": "bad anchor", "glb_applied": True}}),
    ({}, {"status": 502, "nonJson": True},
     {"message": "Request failed (502)", "status": 502, "data": {}}),
    ({"errorMessageTemplate": "Preview failed ({status})"}, {"status": 500, "body": {}},
     {"message": "Preview failed (500)", "status": 500, "data": {}}),
  ], ids=["server-message", "default-message", "template-override"])
  def test_error_carries_message_status_and_data(self, options, response, expected):
    """A failed response rejects with the body's error text or a default, the status and the parsed body."""
    assert run_request(options=options, response=response)["error"] == expected
