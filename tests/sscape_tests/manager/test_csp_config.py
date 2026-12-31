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
LIMITS_CONF = (CONFIG_DIR / "request-limits.conf").read_text(encoding="utf-8")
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


def _broker_cert_copy_block():
  return re.search(r'(if \[ -n "\$\{BROKERROOTCERT\}" \] ; then\n    CERTFILE=.*?\nfi)\n', WEBSERVER_INIT, re.S).group(1)


def _run_broker_ca_steps(tmp_path, certdomain, cert_name):
  """Run webserver-init's --brokerrootcert handling, from the CA file to the final Apache config."""
  ssl_conf = SSL_CONF.replace("scenescape.intel.com", certdomain)
  sites = tmp_path / "sites"
  home = tmp_path / "home"
  sites.mkdir()
  home.mkdir()
  for name, text in (("default-ssl.conf", ssl_conf), ("000-default.conf", _kubernetes_http_proxy_block())):
    (sites / name).write_text(text, encoding="utf-8")
  (tmp_path / "envvars").write_text("", encoding="utf-8")
  env = {**os.environ, "WSHOME": str(home), "CERTFILE": ""}
  if cert_name:
    given = tmp_path / cert_name
    given.write_text("PEM", encoding="utf-8")
    env["BROKERROOTCERT"] = str(given)
  # manager/Dockerfile rewrites the domain in default-ssl.conf only, before webserver-init runs
  assert 's/scenescape.intel.com/$CERTDOMAIN/g" /etc/apache2/sites-available/default-ssl.conf' in MANAGER_DOCKERFILE
  script = "\n".join(("CERTFILE=", _broker_cert_copy_block(), _broker_ca_block()))
  script = script.replace("/etc/apache2/sites-available", str(sites)).replace("/etc/apache2/envvars", str(tmp_path / "envvars"))
  subprocess.run(["bash", "-e", "-c", script], check=True, env=env)  # scenescape-init sources this under set -e
  confs = [(sites / name).read_text(encoding="utf-8") for name in ("default-ssl.conf", "000-default.conf")]
  return confs, ssl_conf, home, tmp_path / "envvars"


@pytest.mark.parametrize("certdomain", ["scenescape.intel.com", "example.org", "cams.corp.example.com"])
def test_brokerrootcert_applies_only_to_the_broker(tmp_path, certdomain):
  confs, _, home, _ = _run_broker_ca_steps(tmp_path, certdomain, "broker-ca.pem")
  broker_ca = f"SSLProxyCACertificateFile {home}/broker-root-ca.pem"
  for conf in confs:
    assert broker_ca in BROKER_PROXY.search(conf).group(1)
    outside = BROKER_PROXY.sub("", conf)
    assert "broker-root-ca.pem" not in outside
    assert f"SSLProxyCACertificateFile {INTERNAL_CA}" in outside  # mapping/autocalibration keep the internal CA


@pytest.mark.parametrize("certdomain", ["scenescape.intel.com", "example.org"])
def test_without_brokerrootcert_the_internal_ca_is_kept(tmp_path, certdomain):
  confs, ssl_conf, _, _ = _run_broker_ca_steps(tmp_path, certdomain, "")
  assert confs == [ssl_conf, _kubernetes_http_proxy_block()]


@pytest.mark.parametrize("cert_name", ["my ca.pem", "a&b.pem", "a#b.pem", "a\\b.pem", "a$b'c.pem", "broker-root-ca.pem"])
def test_brokerrootcert_file_name_cannot_corrupt_the_apache_config(tmp_path, cert_name):
  confs, ssl_conf, home, envvars = _run_broker_ca_steps(tmp_path, "scenescape.intel.com", cert_name)
  for conf, original in zip(confs, (ssl_conf, _kubernetes_http_proxy_block())):
    # exactly one line changes: the broker's CA file, now a fixed name Apache can always parse
    changed = [(a, b) for a, b in zip(original.splitlines(), conf.splitlines()) if a != b]
    assert len(changed) == 1 and len(conf.splitlines()) == len(original.splitlines())
    assert changed[0][1].strip() == f"SSLProxyCACertificateFile {home}/broker-root-ca.pem"
  assert (home / "broker-root-ca.pem").read_text(encoding="utf-8") == "PEM"
  # the value exported for the manager's MQTT client must survive being sourced by a shell
  out = subprocess.run(["bash", "-c", f'. "{envvars}"; printf %s "$BROKERROOTCERT"'], check=True, capture_output=True, text=True)
  assert out.stdout == str(home / cert_name)


def test_broker_chain_depth_stays_at_the_apache_default():
  # 1 = broker certificate signed directly by the trusted CA; other backends are not touched
  for conf in (SSL_CONF, _kubernetes_http_proxy_block()):
    depth = re.search(r"SSLProxyVerifyDepth\s+(\d+)", BROKER_PROXY.search(conf).group(1))
    assert depth and depth.group(1) == "1"
    assert "SSLProxyVerifyDepth" not in BROKER_PROXY.sub("", conf)


def _limits():
  """(pattern or path, limit) for each LimitRequestBody section of the shared limits file, in order."""
  return [(match.group(2), int(match.group(3))) for match in re.finditer(
    r'<(Location|LocationMatch) "([^"]+)">\s*LimitRequestBody (\d+)', LIMITS_CONF)]


def _limit_for(path):
  limit = None
  for pattern, value in _limits():
    if re.match(pattern, path) or pattern == path:
      limit = value  # sections are merged in order of appearance: the last match wins
  return limit


def test_upload_endpoints_have_larger_body_limits_than_the_default():
  uid = "123e4567-e89b-12d3-a456-426614174000"
  default = _limit_for("/")
  assert default == 16 * 1024 * 1024
  for path in ("/scene/create/", f"/scene/update/{uid}/", "/scene/import/", f"/scene/generate-mesh/{uid}/",
               "/asset/create/", "/cam/create/", "/api/v1/scene", "/api/v1/asset", "/api/v1/camera",
               "/api/v1/import-scene/"):
    assert _limit_for(path) >= 160 * 1024 * 1024, path
  for path in ("/api/v1/scene", f"/api/v1/scene/{uid}", f"/api/v1/scene/{uid}/",
               f"/api/v1/scene/{uid}/mapping-artifacts/ndt", f"/api/v1/scene/{uid}/maps/sfm"):
    assert _limit_for(path) >= 512 * 1024 * 1024, path  # MAX_ARTIFACT_BYTES in mapping_store.py
  assert _limit_for("/api/v1/model-directory/") > 512 * 1024 * 1024
  for path in ("/", "/scene/list/", "/api/v1/users", "/api/v1/save-geospatial-snapshot/",
               "/api/v1/scenes"):
    assert _limit_for(path) == default, path


def test_body_limits_are_shared_by_the_https_and_ingress_virtual_hosts():
  # Included outside the virtual hosts, so they apply to port 443 and to the port-80 host behind
  # the Kubernetes ingress alike; neither virtual host may carry its own, diverging limits
  assert re.search(r"^Include /etc/apache2/sites-available/request-limits\.conf$", DEFAULT_CONF, re.M)
  assert "LimitRequestBody" not in SSL_CONF
  assert "LimitRequestBody" not in _kubernetes_http_proxy_block()
  assert "request-limits.conf" in MANAGER_DOCKERFILE


def test_larger_ceilings_apply_to_multipart_uploads_only():
  # JSON bodies are read into memory by the REST parsers, so they keep the default ceiling. Only the
  # proxied mapping and autocalibration routes keep their own, unconditional ceilings.
  sections = re.findall(r'<(?:LocationMatch|Location) "([^"]+)">\s*LimitRequestBody (\d+)(.*?)</(?:LocationMatch|Location)>',
                        LIMITS_CONF, re.S)
  larger = [(path, body) for path, limit, body in sections
            if int(limit) > 16 * 1024 * 1024 and not path.startswith(("/api/v1/mapping/", "/api/v1/autocalibration/"))]
  assert len(larger) >= 3
  for path, body in larger:
    assert re.search(r'<If "%\{REQ:Content-Type\} !~ m#\^multipart/form-data#i">\s*LimitRequestBody 16777216\s*</If>', body), path
