# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Custom 404 page: styled, Go to home action, safe for signed-out visitors."""

import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.urls import reverse

MISSING_PATH = "/definitely/not/a/page/"


@pytest.fixture
def anonymous_client(db):
  return Client()


def test_missing_url_returns_404_with_home_link(anonymous_client):
  response = anonymous_client.get(MISSING_PATH)
  assert response.status_code == 404
  page = response.content.decode()
  assert "Page not found" in page
  assert ">404<" in page.replace(" ", "").replace("\n", "")
  assert f'href="{reverse("index")}"' in page
  assert "Go to home" in page


def test_back_button_is_hidden_until_script_confirms_history(anonymous_client):
  page = anonymous_client.get(MISSING_PATH).content.decode()
  assert 'id="ss-404-back"' in page
  back_tag = page[page.index('id="ss-404-back"'):]
  assert "hidden" in back_tag[:back_tag.index(">")]
  assert "js/not-found.js" in page
  assert "js/theme-boot.js" in page


def test_signed_in_user_gets_the_same_page(db):
  user = User.objects.create_user("nf-user", password="x")
  client = Client()
  client.force_login(user)
  response = client.get(MISSING_PATH)
  assert response.status_code == 404
  assert "Go to home" in response.content.decode()


def test_requested_path_is_never_echoed(anonymous_client):
  hostile = "/<script>alert(1)</script>/"
  response = anonymous_client.get(hostile)
  assert response.status_code == 404
  page = response.content.decode()
  assert "alert(1)" not in page
  assert "<script>alert" not in page


def test_missing_api_path_returns_json_404(anonymous_client):
  response = anonymous_client.get("/api/v1/definitely-missing/")
  assert response.status_code == 404
  assert response["Content-Type"].startswith("application/json")
  assert "detail" in response.json()


def test_json_accept_on_html_path_returns_json_404(anonymous_client):
  response = anonymous_client.get(MISSING_PATH, HTTP_ACCEPT="application/json")
  assert response.status_code == 404
  assert response["Content-Type"].startswith("application/json")
  assert "detail" in response.json()


def test_hostile_api_path_is_never_echoed(anonymous_client):
  response = anonymous_client.get("/api/<script>alert(1)</script>/")
  assert response.status_code == 404
  assert "alert(1)" not in response.content.decode()
