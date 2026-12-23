# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Browser security headers and proxy hardening shipped in the manager Apache configuration."""

import os
import re
import subprocess
from pathlib import Path

import pytest

CONFIG_DIR = Path(__file__).resolve().parents[3] / "manager" / "config"
DEFAULT_CONF = (CONFIG_DIR / "000-default.conf").read_text(encoding="utf-8")
OPENCV_CONF = (CONFIG_DIR / "csp-opencv.conf").read_text(encoding="utf-8")
SSL_CONF = (CONFIG_DIR / "default-ssl.conf").read_text(encoding="utf-8")
WEBSERVER_INIT = (CONFIG_DIR / "webserver-init").read_text(encoding="utf-8")


def _script_src():
  policy = re.search(r'Header set Content-Security-Policy "([^"]+)"', DEFAULT_CONF).group(1)
  return re.search(r"script-src ([^;]+);", policy).group(1).split()


def test_default_policy_has_no_unsafe_eval():
  assert "'unsafe-eval'" not in DEFAULT_CONF
  assert "'unsafe-eval'" not in _script_src()


def test_script_src_has_no_wildcard_origins():
  assert not [source for source in _script_src() if "*" in source]


def test_opencv_exception_is_limited_to_the_pages_loading_opencv():
  match = re.search(r'<LocationMatch "([^"]+)">', OPENCV_CONF)
  pattern = re.compile(match.group(1))
  uid = "123e4567-e89b-12d3-a456-426614174000"
  for path in ("/cam/calibrate/7", f"/scene/detail/{uid}/"):
    assert pattern.match(path), path
  for path in ("/", f"/{uid}/", "/scene/list/", "/cam/list/", "/admin/", "/cam/calibrate/7/x"):
    assert not pattern.match(path), path
  assert "Include /etc/apache2/sites-available/csp-opencv.conf" in DEFAULT_CONF


def test_referrer_policy_is_limited_to_the_map_provider_pages():
  match = re.search(r'<LocationMatch "([^"]+)">\s*Header set Referrer-Policy "([^"]+)"', DEFAULT_CONF)
  assert match.group(2) == "strict-origin-when-cross-origin"
  pattern = re.compile(match.group(1))
  uid = "123e4567-e89b-12d3-a456-426614174000"
  for path in ("/scene/create/", f"/scene/update/{uid}/"):
    assert pattern.match(path), path
  for path in ("/", "/scene/list/", f"/scene/detail/{uid}/", f"/scene/update/{uid}/x", "/scene/create/x"):
    assert not pattern.match(path), path


def _kubernetes_http_proxy_block():
  return re.search(r"i \\\n(.*?)WSGIPassAuthorization On' ", WEBSERVER_INIT, re.S).group(1)


def test_backend_certificates_are_verified_on_both_virtual_hosts():
  # 443 virtual host and the port-80 one that webserver-init extends in Kubernetes (Helm ingress)
  for conf in (SSL_CONF, _kubernetes_http_proxy_block()):
    assert re.search(r"SSLProxyCheckPeerName\s+on", conf)
    assert re.search(r"SSLProxyVerify\s+require", conf)
    assert "SSLProxyCACertificateFile" in conf


def test_locally_generated_proxy_errors_are_generic_on_both_virtual_hosts():
  # mod_proxy reports DNS failures as 500, connection and gateway failures as 502-504
  for conf in (SSL_CONF, _kubernetes_http_proxy_block()):
    for status in (500, 502, 503, 504):
      assert re.search(rf'ErrorDocument {status} "[^"]+"', conf), status
    assert "ProxyErrorOverride" not in conf


BROKER_PROXY = re.compile(r'<Proxy "wss://broker\.[^"/]+:1884/">(.*?)</Proxy>', re.S)
MANAGER_DOCKERFILE = (CONFIG_DIR.parent / "Dockerfile").read_text(encoding="utf-8")
INTERNAL_CA = "/run/secrets/certs/scenescape-ca.pem"


def test_broker_has_its_own_trust_section_on_both_virtual_hosts():
  for conf in (SSL_CONF, _kubernetes_http_proxy_block()):
    section = BROKER_PROXY.search(conf)
    assert section, "no <Proxy> section for the broker"
    assert f"SSLProxyCACertificateFile {INTERNAL_CA}" in section.group(1)
    # the section comes before the /mqtt ProxyPass it applies to
    assert conf.index(section.group(0)) < conf.index("ProxyPass /mqtt ")


def _broker_ca_block():
  return re.search(r'(if \[ -n "\$\{CERTFILE\}" \] ; then\n.*?\nfi)\n', WEBSERVER_INIT, re.S).group(1)


def _patched_confs(tmp_path, certfile, certdomain="scenescape.intel.com"):
  # manager/Dockerfile rewrites the domain in default-ssl.conf only, before webserver-init runs
  assert 's/scenescape.intel.com/$CERTDOMAIN/g" /etc/apache2/sites-available/default-ssl.conf' in MANAGER_DOCKERFILE
  ssl_conf = SSL_CONF.replace("scenescape.intel.com", certdomain)
  for name, text in (("default-ssl.conf", ssl_conf), ("000-default.conf", _kubernetes_http_proxy_block())):
    (tmp_path / name).write_text(text, encoding="utf-8")
  script = _broker_ca_block().replace("/etc/apache2/sites-available", str(tmp_path))
  subprocess.run(["bash", "-c", script], check=True, env={**os.environ, "CERTFILE": certfile})
  return [(tmp_path / name).read_text(encoding="utf-8") for name in ("default-ssl.conf", "000-default.conf")], ssl_conf


@pytest.mark.parametrize("certdomain", ["scenescape.intel.com", "example.org", "cams.corp.example.com"])
def test_brokerrootcert_applies_only_to_the_broker(tmp_path, certdomain):
  broker_ca = "/home/www-data/broker-ca.pem"
  confs, _ = _patched_confs(tmp_path, broker_ca, certdomain)
  for conf in confs:
    assert f"SSLProxyCACertificateFile {broker_ca}" in BROKER_PROXY.search(conf).group(1)
    outside = BROKER_PROXY.sub("", conf)
    assert broker_ca not in outside
    assert f"SSLProxyCACertificateFile {INTERNAL_CA}" in outside  # mapping/autocalibration keep the internal CA


@pytest.mark.parametrize("certdomain", ["scenescape.intel.com", "example.org"])
def test_without_brokerrootcert_the_internal_ca_is_kept(tmp_path, certdomain):
  confs, ssl_conf = _patched_confs(tmp_path, "", certdomain)
  assert confs == [ssl_conf, _kubernetes_http_proxy_block()]
