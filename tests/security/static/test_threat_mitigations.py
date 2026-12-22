# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Static security checks for repository configuration and source.

These tests read files from the repository and make pattern or structure assertions;
they do not start services or exercise runtime behavior. A failing test means the
checked-in configuration or source does not currently satisfy the asserted mitigation.
It is not, by itself, proof that the issue is exploitable.

Run the complete set with: pytest tests/security/static
"""

import ast
import json
import re
from pathlib import Path

import pytest
import yaml


REPO_ROOT = Path(__file__).resolve().parents[3]


def _read_text(relative_path: str) -> str:
  return (REPO_ROOT / relative_path).read_text(encoding="utf-8")


def _load_yaml(relative_path: str) -> dict:
  data = yaml.safe_load(_read_text(relative_path))
  assert isinstance(data, dict), f"{relative_path} must contain a YAML object"
  return data


@pytest.mark.test_name("NEX-T32154")
def test_t001_broker_rejects_anonymous_clients(result_recorder):
  """
  ## Name
  T-001 Broker Authentication Configuration

  ## Objective
  Check the Mosquitto configuration for anonymous access and an authentication backend.

  ## Steps
  1. Read dlstreamer-pipeline-server/mosquitto/mosquitto-secure.conf.
  2. Verify it does not explicitly allow anonymous access and defines an authentication backend.
  """
  content = _read_text("dlstreamer-pipeline-server/mosquitto/mosquitto-secure.conf")

  assert not re.search(r"(?im)^\s*allow_anonymous\s+true\s*$", content)
  assert re.search(r"(?im)^\s*(password_file|plugin|auth_plugin)\s+\S+", content)
  result_recorder.success()


@pytest.mark.test_name("NEX-T32155")
def test_t003_helm_broker_nodeport_is_disabled_by_default(result_recorder):
  """
  ## Name
  T-003 Helm Broker NodePort Default

  ## Objective
  Check whether the Helm chart disables the broker NodePort by default.

  ## Steps
  1. Parse kubernetes/scenescape-chart/values.yaml.
  2. Verify mqttService.nodePort.enabled is false.
  """
  values = _load_yaml("kubernetes/scenescape-chart/values.yaml")

  assert values["mqttService"]["nodePort"]["enabled"] is False
  result_recorder.success()


@pytest.mark.test_name("NEX-T32156")
def test_t005_controller_validates_inbound_detection_messages(result_recorder):
  """
  ## Name
  T-005 Controller Inbound Schema Validation

  ## Objective
  Check the controller source for detector and external-source schema validation calls.

  ## Steps
  1. Read controller/src/controller/scene_controller.py.
  2. Verify it contains schema validation calls for detector and external_source messages.
  """
  content = _read_text("controller/src/controller/scene_controller.py")

  assert re.search(r'schema_val\.validateMessage\("detector"', content)
  assert re.search(r'schema_val\.validateMessage\("external_source"', content)
  result_recorder.success()


@pytest.mark.test_name("NEX-T32157")
def test_t006_service_accounts_are_not_superusers(result_recorder):
  """
  ## Name
  T-006 Service Account Superuser Configuration

  ## Objective
  Check whether configured service accounts are marked as Django superusers.

  ## Steps
  1. Parse manager/config/user_access_config.json.
  2. Verify no configured account has is_superuser set to true.
  """
  config = json.loads(_read_text("manager/config/user_access_config.json"))

  assert all(not account.get("is_superuser", False) for account in config.values())
  result_recorder.success()


@pytest.mark.test_name("NEX-T32158")
def test_t007_broker_does_not_mount_the_entire_secrets_directory(result_recorder):
  """
  ## Name
  T-007 Broker Secrets Directory Mount

  ## Objective
  Check that the example Compose file does not mount the entire secrets directory into Mosquitto.

  ## Steps
  1. Read sample_data/compose/compose.dl-streamer-example.yml.
  2. Verify the ${SECRETSDIR}:/mosquitto/secrets mount is absent.
  """
  content = _read_text("sample_data/compose/compose.dl-streamer-example.yml")

  assert "${SECRETSDIR}:/mosquitto/secrets" not in content
  result_recorder.success()


@pytest.mark.test_name("NEX-T32159")
def test_t008_mapping_api_enforces_authentication(result_recorder):
  """
  ## Name
  T-008 Mapping API Authentication Hook

  ## Objective
  Check the Mapping API source for an authentication-related hook or token check.

  ## Steps
  1. Read mapping/src/api_service_base.py.
  2. Verify it contains before_request, login_required, Authorization, or verify_token.
  """
  content = _read_text("mapping/src/api_service_base.py")

  assert re.search(r"(before_request|login_required|Authorization|verify_token)", content)
  result_recorder.success()


@pytest.mark.test_name("NEX-T32160")
def test_t009_reid_grpc_server_does_not_bind_an_insecure_port(result_recorder):
  """
  ## Name
  T-009 ReID gRPC Plaintext Listener

  ## Objective
  Check the ReID server source for insecure gRPC port binding.

  ## Steps
  1. Read reid/src/reid/server.py.
  2. Verify it does not contain an add_insecure_port call.
  """
  content = _read_text("reid/src/reid/server.py")

  assert "add_insecure_port(" not in content
  result_recorder.success()


@pytest.mark.test_name("NEX-T32161")
def test_t010_broker_limits_message_size(result_recorder):
  """
  ## Name
  T-010 Broker Message Size Configuration

  ## Objective
  Check that the Mosquitto configuration enforces a bounded MQTT message size.

  ## Steps
  1. Read dlstreamer-pipeline-server/mosquitto/mosquitto-secure.conf.
  2. Verify an active max_packet_size or message_size_limit directive has a positive value,
     since Mosquitto treats 0 as unlimited.
  """
  content = _read_text("dlstreamer-pipeline-server/mosquitto/mosquitto-secure.conf")

  limits = re.findall(r"(?m)^\s*(?:max_packet_size|message_size_limit)\s+(\d+)\s*$", content)
  assert any(int(limit) > 0 for limit in limits)
  result_recorder.success()


@pytest.mark.test_name("NEX-T32162")
def test_t011_demo_rtsp_port_is_not_published_on_all_interfaces(result_recorder):
  """
  ## Name
  T-011 Queuing Demo RTSP Port Binding

  ## Objective
  Check the queuing demo Compose file for its unrestricted RTSP port mapping pattern.

  ## Steps
  1. Read sample_data/demo_scenes/Queuing/compose.queuing-video.yml.
  2. Verify the unrestricted ${VIDEOSOURCE_PORT:-8554}:8554 mapping pattern is absent.
  """
  content = _read_text("sample_data/demo_scenes/Queuing/compose.queuing-video.yml")

  assert not re.search(r"-\s*.?\$\{VIDEOSOURCE_PORT:-8554\}:8554", content)
  result_recorder.success()


@pytest.mark.test_name("NEX-T32163")
def test_t012_manager_build_does_not_download_an_unpinned_latest_artifact(result_recorder):
  """
  ## Name
  T-012 Manager Build Latest Artifact Download

  ## Objective
  Check the Manager Dockerfile for an unpinned latest download URL.

  ## Steps
  1. Read manager/Dockerfile.
  2. Verify files/latest/download is absent.
  """
  content = _read_text("manager/Dockerfile")

  assert "files/latest/download" not in content
  result_recorder.success()


@pytest.mark.test_name("NEX-T32164")
def test_t013_postgres_pod_does_not_disable_apparmor(result_recorder):
  """
  ## Name
  T-013 PostgreSQL AppArmor Configuration

  ## Objective
  Check the PostgreSQL Helm workload template for an unconfined AppArmor setting.

  ## Steps
  1. Read kubernetes/scenescape-chart/templates/pgserver/statefulset.yaml.
  2. Verify the template does not contain unconfined.
  """
  content = _read_text(
    "kubernetes/scenescape-chart/templates/pgserver/statefulset.yaml")

  assert "unconfined" not in content
  result_recorder.success()


@pytest.mark.test_name("NEX-T32165")
def test_t014_web_container_enables_no_new_privileges(result_recorder):
  """
  ## Name
  T-014 Web Container No New Privileges

  ## Objective
  Check the example Compose web service for the no-new-privileges security option.

  ## Steps
  1. Parse sample_data/compose/compose.dl-streamer-example.yml.
  2. Verify services.web.security_opt equals a list containing no-new-privileges:true.
  """
  compose = _load_yaml("sample_data/compose/compose.dl-streamer-example.yml")
  web = compose["services"]["web"]

  assert web.get("security_opt") == ["no-new-privileges:true"]
  result_recorder.success()


@pytest.mark.test_name("NEX-T32166")
def test_t015_service_password_is_not_written_to_env_file(result_recorder):
  """
  ## Name
  T-015 Service Password in Environment File

  ## Objective
  Check the Makefile for copying controller authentication data into an environment file.

  ## Steps
  1. Read the root Makefile.
  2. Verify the CONTROLLER_AUTH assignment using a cat command is absent.
  """
  content = _read_text("Makefile")

  assert "CONTROLLER_AUTH=$$(cat" not in content
  result_recorder.success()


@pytest.mark.test_name("NEX-T32167")
def test_t016_allowed_hosts_are_not_wildcarded_by_default(result_recorder):
  """
  ## Name
  T-016 Default Allowed Hosts

  ## Objective
  Check the Makefile for a wildcard allowed-hosts assignment.

  ## Steps
  1. Read the root Makefile.
  2. Verify SCENESCAPE_ALLOWED_HOSTS=* is absent.
  """
  content = _read_text("Makefile")

  assert "SCENESCAPE_ALLOWED_HOSTS=*" not in content
  result_recorder.success()


@pytest.mark.test_name("NEX-T32168")
def test_t017_tracker_container_is_read_only_and_drops_capabilities(result_recorder):
  """
  ## Name
  T-017 Tracker Container Filesystem and Capabilities

  ## Objective
  Check the example tracker container's read-only filesystem and capability settings.

  ## Steps
  1. Parse sample_data/compose/compose.dl-streamer-example.yml.
  2. Verify services.tracker.read_only is true and cap_drop equals a list containing ALL.
  """
  compose = _load_yaml("sample_data/compose/compose.dl-streamer-example.yml")
  tracker = compose["services"]["tracker"]

  assert tracker.get("read_only") is True
  assert tracker.get("cap_drop") == ["ALL"]
  result_recorder.success()


@pytest.mark.test_name("NEX-T32169")
def test_t020_model_zip_extraction_checks_uncompressed_size(result_recorder):
  """
  ## Name
  T-020 Model Archive Uncompressed Size Check

  ## Objective
  Check the model directory source for a reference to uncompressed archive member size.

  ## Steps
  1. Read manager/src/manager/model_directory_view.py.
  2. Verify the source contains file_size.
  """
  content = _read_text("manager/src/manager/model_directory_view.py")

  assert "file_size" in content
  result_recorder.success()


@pytest.mark.test_name("NEX-T32170")
def test_t021_model_directory_responses_do_not_echo_raw_exceptions(result_recorder):
  """
  ## Name
  T-021 Model Directory Raw Exception Text

  ## Objective
  Check model directory source for a particular raw-exception interpolation pattern.

  ## Steps
  1. Read manager/src/manager/model_directory_view.py.
  2. Verify no single-quoted f-string interpolates str(e).
  """
  content = _read_text("manager/src/manager/model_directory_view.py")

  assert not re.search(r"f'[^']*\{str\(e\)", content)
  result_recorder.success()


@pytest.mark.test_name("NEX-T32171")
def test_t022_django_debug_is_disabled_by_default(result_recorder):
  """
  ## Name
  T-022 Django Debug Default

  ## Objective
  Check that the Django settings source defaults DJANGO_DEBUG to False.

  ## Steps
  1. Read manager/src/manager/settings.py.
  2. Verify the DEBUG assignment reads DJANGO_DEBUG with a False string default.
  """
  content = _read_text("manager/src/manager/settings.py")

  assert re.search(r"DEBUG\s*=\s*os\.getenv\('DJANGO_DEBUG',\s*'False'\)", content)
  result_recorder.success()


@pytest.mark.test_name("NEX-T32172")
def test_t023_session_and_csrf_cookies_are_secure(result_recorder):
  """
  ## Name
  T-023 Session and CSRF Cookie Security Flags

  ## Objective
  Check the Manager settings source for secure cookie flags.

  ## Steps
  1. Read manager/src/manager/settings.py.
  2. Verify SESSION_COOKIE_SECURE, CSRF_COOKIE_SECURE, and SESSION_COOKIE_HTTPONLY are true.
  """
  content = _read_text("manager/src/manager/settings.py")

  assert re.search(r"SESSION_COOKIE_SECURE\s*=\s*True", content)
  assert re.search(r"CSRF_COOKIE_SECURE\s*=\s*True", content)
  assert re.search(r"SESSION_COOKIE_HTTPONLY\s*=\s*True", content)
  result_recorder.success()


@pytest.mark.test_name("NEX-T32173")
def test_t024_public_tls_listener_rejects_tls12(result_recorder):
  """
  ## Name
  T-024 Apache TLS Protocol Configuration

  ## Objective
  Check the public Apache TLS configuration for a TLS 1.3-only directive.

  ## Steps
  1. Read manager/config/default-ssl.conf.
  2. Verify an active SSLProtocol directive specifies -all +TLSv1.3.
  """
  content = _read_text("manager/config/default-ssl.conf")

  assert re.search(r"(?m)^\s*SSLProtocol\s+-all\s+\+TLSv1\.3\s*$", content)
  result_recorder.success()


@pytest.mark.test_name("NEX-T32174")
def test_t025_controller_tracing_does_not_force_insecure_transport(result_recorder):
  """
  ## Name
  T-025 Controller Tracing Transport

  ## Objective
  Check controller tracing source for a hard-coded insecure transport setting.

  ## Steps
  1. Read controller/src/controller/observability/tracing.py.
  2. Verify insecure=True is absent.
  """
  content = _read_text("controller/src/controller/observability/tracing.py")

  assert "insecure=True" not in content
  result_recorder.success()


@pytest.mark.test_name("NEX-T32175")
def test_t026_postgres_port_is_not_published(result_recorder):
  """
  ## Name
  T-026 PostgreSQL Host Port Publishing

  ## Objective
  Check whether the example PostgreSQL service publishes a host port.

  ## Steps
  1. Parse sample_data/compose/compose.dl-streamer-example.yml.
  2. Verify services.pgserver has no non-null ports entry.
  """
  compose = _load_yaml("sample_data/compose/compose.dl-streamer-example.yml")

  assert compose["services"]["pgserver"].get("ports") is None
  result_recorder.success()


@pytest.mark.test_name("NEX-T32176")
def test_t027_ntp_port_is_not_published(result_recorder):
  """
  ## Name
  T-027 NTP Host Port Publishing

  ## Objective
  Check whether the example NTP service publishes a host port.

  ## Steps
  1. Parse sample_data/compose/compose.dl-streamer-example.yml.
  2. Verify services.ntpserv has no non-null ports entry.
  """
  compose = _load_yaml("sample_data/compose/compose.dl-streamer-example.yml")

  assert compose["services"]["ntpserv"].get("ports") is None
  result_recorder.success()


@pytest.mark.test_name("NEX-T32177")
def test_t029_proxy_checks_backend_certificate_names(result_recorder):
  """
  ## Name
  T-029 Proxy Backend Certificate Name Verification

  ## Objective
  Check the Apache TLS configuration for disabled backend certificate-name verification.

  ## Steps
  1. Read manager/config/default-ssl.conf.
  2. Verify SSLProxyCheckPeerName off is absent.
  """
  content = _read_text("manager/config/default-ssl.conf")

  assert "SSLProxyCheckPeerName off" not in content
  result_recorder.success()


@pytest.mark.test_name("NEX-T32178")
def test_t031_calibration_model_hash_is_verified(result_recorder):
  """
  ## Name
  T-031 Calibration Model SHA-256 Verification

  ## Objective
  Check that the calibration model loader compares the computed SHA-256 digest with the
  expected digest and rejects the model on a mismatch.

  ## Steps
  1. Parse autocalibration/tools/ondemand_model_loader.py.
  2. Locate check_model_integrity and verify it contains an inequality comparison against
     EXPECTED_SHA256.
  3. Verify the branch taken on a mismatch returns False.
  """
  tree = ast.parse(_read_text("autocalibration/tools/ondemand_model_loader.py"))
  function = next(
    node for node in ast.walk(tree)
    if isinstance(node, ast.FunctionDef) and node.name == "check_model_integrity"
  )
  mismatch_branches = [
    node for node in ast.walk(function)
    if isinstance(node, ast.If)
    and isinstance(node.test, ast.Compare)
    and isinstance(node.test.ops[0], ast.NotEq)
    and "EXPECTED_SHA256" in ast.unparse(node.test)
  ]

  assert len(mismatch_branches) == 1
  assert any(
    isinstance(node, ast.Return)
    and isinstance(node.value, ast.Constant)
    and node.value.value is False
    for node in ast.walk(ast.Module(body=mismatch_branches[0].body, type_ignores=[]))
  )
  result_recorder.success()


@pytest.mark.test_name("NEX-T32179")
def test_t033_manager_logging_is_configured(result_recorder):
  """
  ## Name
  T-033 Manager Logging Configuration

  ## Objective
  Check the Manager settings source for a top-level logging configuration.

  ## Steps
  1. Read manager/src/manager/settings.py.
  2. Verify a top-level LOGGING assignment is present.
  """
  content = _read_text("manager/src/manager/settings.py")

  assert re.search(r"(?m)^LOGGING\s*=", content)
  result_recorder.success()


@pytest.mark.test_name("NEX-T32180")
def test_t034_content_security_policy_does_not_allow_unsafe_eval(result_recorder):
  """
  ## Name
  T-034 Content Security Policy Unsafe Eval

  ## Objective
  Check the Apache default-site configuration for unsafe-eval.

  ## Steps
  1. Read manager/config/000-default.conf.
  2. Verify the quoted unsafe-eval token is absent.
  """
  content = _read_text("manager/config/000-default.conf")

  assert "'unsafe-eval'" not in content
  result_recorder.success()


@pytest.mark.test_name("NEX-T32181")
def test_t035_cluster_analytics_webui_enforces_authentication(result_recorder):
  """
  ## Name
  T-035 Cluster Analytics WebUI Authentication Hook

  ## Objective
  Check Cluster Analytics WebUI source for an authentication-related hook.

  ## Steps
  1. Read cluster_analytics/tools/webui/web_ui.py.
  2. Verify it contains login_required, before_request, or Authorization.
  """
  content = _read_text("cluster_analytics/tools/webui/web_ui.py")

  assert re.search(r"(login_required|before_request|Authorization)", content)
  result_recorder.success()


def _unpinned_action_references(workflow: dict) -> list:
  """Return external action references that are not pinned to a full commit SHA."""
  references = []
  for job in workflow.get("jobs", {}).values():
    references.append(job.get("uses"))
    references.extend(step.get("uses") for step in job.get("steps", []))
  external = [
    ref for ref in references
    if ref and not ref.startswith(("./", "docker://"))
  ]
  return [ref for ref in external if not re.fullmatch(r".+@[0-9a-f]{40}", ref)]


@pytest.mark.test_name("NEX-T32182")
def test_t039_codeql_actions_are_pinned_to_commit_shas(result_recorder):
  """
  ## Name
  T-039 CodeQL Workflow Action References

  ## Objective
  Check that every external action or reusable workflow used by the CodeQL workflow is
  pinned to a full commit SHA.

  ## Steps
  1. Parse .github/workflows/codeql.yml.
  2. Collect the uses references of all jobs and steps, excluding local and docker:// references.
  3. Verify each reference ends with @ followed by a 40-character hexadecimal commit SHA.
  """
  workflow = _load_yaml(".github/workflows/codeql.yml")

  assert _unpinned_action_references(workflow) == []
  result_recorder.success()


@pytest.mark.test_name("NEX-T32183")
def test_t040_apache_connection_limits_are_configured(result_recorder):
  """
  ## Name
  T-040 Apache Per-IP Connection Limit

  ## Objective
  Check the Manager Dockerfile for the Apache per-IP connection limit directive.

  ## Steps
  1. Read manager/Dockerfile.
  2. Verify it contains QS_SrvMaxConnPerIP.
  """
  content = _read_text("manager/Dockerfile")

  assert "QS_SrvMaxConnPerIP" in content
  result_recorder.success()


@pytest.mark.test_name("NEX-T32184")
def test_t041_hardening_guide_covers_api_key_protection(result_recorder):
  """
  ## Name
  T-041 API Key Hardening Guidance

  ## Objective
  Check the hardening guide for API key guidance.

  ## Steps
  1. Read docs/user-guide/additional-resources/hardening-guide.md.
  2. Verify it contains API key.
  """
  content = _read_text("docs/user-guide/additional-resources/hardening-guide.md")

  assert "API key" in content
  result_recorder.success()


@pytest.mark.test_name("NEX-T32185")
def test_t043_tracker_observation_processor_client_has_tls_credentials_path(result_recorder):
  """
  ## Name
  T-043 Tracker Observation Processor TLS Configuration

  ## Objective
  Check Tracker client source for TLS credentials, proxy disabling, and an insecure-mode branch.

  ## Steps
  1. Read tracker/src/grpc_observation_processor_client.cpp.
  2. Verify it contains the TLS credentials call, disabled HTTP proxy option, and insecure branch.
  """
  content = _read_text("tracker/src/grpc_observation_processor_client.cpp")

  assert "grpc::SslCredentials(options)" in content
  assert "GRPC_ARG_ENABLE_HTTP_PROXY, 0" in content
  assert "if (config.insecure)" in content
  result_recorder.success()


@pytest.mark.test_name("NEX-T32186")
def test_t044_observation_processor_requires_client_authentication(result_recorder):
  """
  ## Name
  T-044 Observation Processor Client Authentication

  ## Objective
  Check the Observation Processor TLS source for required client authentication.

  ## Steps
  1. Read observation_processor/src/observation_processor/grpc_tls.py.
  2. Verify the source sets require_client_auth to True.
  """
  content = _read_text("observation_processor/src/observation_processor/grpc_tls.py")

  assert re.search(r"require_client_auth\s*=\s*True", content)
  result_recorder.success()


@pytest.mark.test_name("NEX-T32187")
def test_t046_mapping_identifiers_are_fully_matched(result_recorder):
  """
  ## Name
  T-046 Mapping Identifier Full-String Validation

  ## Objective
  Check Mapping source for full-string camera and request identifier matching.

  ## Steps
  1. Read mapping/src/api_service_base.py.
  2. Verify both identifier patterns use fullmatch and neither uses match.
  """
  content = _read_text("mapping/src/api_service_base.py")

  assert "CAMERA_ID_PATTERN.fullmatch(" in content
  assert "_REQUEST_ID_RE.fullmatch(" in content
  assert not re.search(r"CAMERA_ID_PATTERN\.match\(", content)
  assert not re.search(r"_REQUEST_ID_RE\.match\(", content)
  result_recorder.success()


@pytest.mark.test_name("NEX-T32188")
def test_t047_mqtt_callback_exceptions_are_contained(result_recorder):
  """
  ## Name
  T-047 MQTT Callback Exception Handling

  ## Objective
  Check MQTT source for callback exception logging and received-condition handling.

  ## Steps
  1. Read scene_common/src/scene_common/mqtt.py.
  2. Verify it contains the callback exception message and receivedCondition context manager.
  """
  content = _read_text("scene_common/src/scene_common/mqtt.py")

  assert "Exception in MQTT callback" in content
  assert "with self.receivedCondition:" in content
  result_recorder.success()


@pytest.mark.test_name("NEX-T32189")
def test_t048_manager_dlsps_client_authenticates_to_dlsps(result_recorder):
  """
  ## Name
  T-048 Manager DLSPS Client Authentication

  ## Objective
  Check the DLSPS client source for an authorization header or client certificate argument.

  ## Steps
  1. Read manager/src/manager/dlsps/client.py.
  2. Verify it contains an authorization string or cert assignment.
  """
  content = _read_text("manager/src/manager/dlsps/client.py")

  assert re.search(r"""(?i)["']authorization["']|\bcert\s*=""", content)
  result_recorder.success()


@pytest.mark.test_name("NEX-T32190")
def test_t051_dlsps_container_is_hardened(result_recorder):
  """
  ## Name
  T-051 DLSPS Container Filesystem and Capabilities

  ## Objective
  Check DLSPS demo container capability and read-only filesystem settings.

  ## Steps
  1. Parse sample_data/mlops_flow/compose.dlsps2.yml.
  2. Verify the DLSPS service drops ALL capabilities and sets read_only to true.
  """
  compose = _load_yaml("sample_data/mlops_flow/compose.dlsps2.yml")
  dlsps = compose["services"]["dlstreamer-pipeline-server"]

  assert dlsps.get("cap_drop") == ["ALL"]
  assert dlsps.get("read_only") is True
  result_recorder.success()
