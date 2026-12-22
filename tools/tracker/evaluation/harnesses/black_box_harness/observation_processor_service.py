# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Observation processor service in Docker, shared by BlackBoxHarness and the observation replay.

The service loads scenes, cameras and assets from the mock Manager REST API and serves
plaintext gRPC on the run network. ``BlackBoxHarness`` starts it next to the tracker or
controller; ``observation_processor_session()`` runs it alone, with a broker and the mock
Manager, for clients that call it directly (``tools/tracker/evaluation/replay``).

The Docker client is passed explicitly, so callers (and their tests) choose it.
"""

import socket
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

from utils.format_converters import write_json
from harnesses.black_box_harness.mock_manager import run as run_mock_manager

# gRPC port, service name and the settings limits mirror the clients' own limits.
OBSERVATION_PROCESSOR_PORT = 50052
OBSERVATION_PROCESSOR_SERVICE = "scenescape.observation_processor.v1.ObservationProcessorService"
OBSERVATION_PROCESSOR_MODES = ("auto", "full", "frustum_only")
OBSERVATION_PROCESSOR_MIN_TIMEOUT_MS = 1
OBSERVATION_PROCESSOR_MAX_TIMEOUT_MS = 100
DEFAULT_OBSERVATION_PROCESSOR_MODE = "auto"
DEFAULT_OBSERVATION_PROCESSOR_TIMEOUT_MS = 50
DEFAULT_OBSERVATION_PROCESSOR_READY_TIMEOUT_S = 60.0

# Run inside the service container: exit 0 only when the readiness service is
# SERVING (the image's own healthcheck covers liveness only).
OBSERVATION_PROCESSOR_HEALTH_PROBE = (
    "import sys, grpc\n"
    "from grpc_health.v1 import health_pb2, health_pb2_grpc\n"
    "channel = grpc.insecure_channel('localhost:{port}')\n"
    "request = health_pb2.HealthCheckRequest(service='{service}')\n"
    "reply = health_pb2_grpc.HealthStub(channel).Check(request, timeout=2)\n"
    "sys.exit(0 if reply.status == health_pb2.HealthCheckResponse.SERVING else 1)\n"
).format(port=OBSERVATION_PROCESSOR_PORT, service=OBSERVATION_PROCESSOR_SERVICE)

# Mock Manager REST credentials (arbitrary — the server accepts any)
MOCK_MANAGER_USER = "harness"
MOCK_MANAGER_PASSWORD = "harness"

# Disable proxying inside harness containers.
NO_PROXY_ENVS: Dict[str, str] = {
    "http_proxy": "", "https_proxy": "", "no_proxy": "*",
    "HTTP_PROXY": "", "HTTPS_PROXY": "", "NO_PROXY": "*",
}

# Mosquitto config that allows anonymous connections on port 1883
MOSQUITTO_CONF = """\
listener 1883
allow_anonymous true
"""

_SESSION_MANAGER_AUTH = "/workspace/manager_auth.json"
_SESSION_WORKSPACE = "/replay"


@dataclass(frozen=True)
class ObservationProcessorSettings:
  """Settings of the optional observation processor service."""
  enabled: bool = False
  image: str = ""
  mode: str = DEFAULT_OBSERVATION_PROCESSOR_MODE
  timeout_ms: int = DEFAULT_OBSERVATION_PROCESSOR_TIMEOUT_MS
  ready_timeout_s: float = DEFAULT_OBSERVATION_PROCESSOR_READY_TIMEOUT_S


def parse_observation_processor(cfg: Optional[Dict[str, Any]]) -> ObservationProcessorSettings:
  """Validate the ``observation_processor`` config block.

  A missing block or ``enabled: false`` disables the service; the other keys
  are then ignored.  Validation mirrors the clients' own limits.
  """
  if cfg is None:
    return ObservationProcessorSettings()
  if not isinstance(cfg, dict):
    raise ValueError("observation_processor must be a dictionary")
  if not cfg.get("enabled", False):
    return ObservationProcessorSettings()
  if not cfg.get("image"):
    raise ValueError("observation_processor must contain 'image' when enabled")
  mode = str(cfg.get("mode", DEFAULT_OBSERVATION_PROCESSOR_MODE))
  if mode not in OBSERVATION_PROCESSOR_MODES:
    raise ValueError(
        f"observation_processor.mode must be one of {OBSERVATION_PROCESSOR_MODES}, got: {mode!r}"
    )
  timeout_ms = int(cfg.get("timeout_ms", DEFAULT_OBSERVATION_PROCESSOR_TIMEOUT_MS))
  if not OBSERVATION_PROCESSOR_MIN_TIMEOUT_MS <= timeout_ms <= OBSERVATION_PROCESSOR_MAX_TIMEOUT_MS:
    raise ValueError(
        "observation_processor.timeout_ms must be in "
        f"[{OBSERVATION_PROCESSOR_MIN_TIMEOUT_MS}, {OBSERVATION_PROCESSOR_MAX_TIMEOUT_MS}], "
        f"got: {timeout_ms}"
    )
  return ObservationProcessorSettings(
      enabled=True,
      image=str(cfg["image"]),
      mode=mode,
      timeout_ms=timeout_ms,
      ready_timeout_s=float(cfg.get("ready_timeout_s", DEFAULT_OBSERVATION_PROCESSOR_READY_TIMEOUT_S)),
  )


def observation_processor_envs(
    prefix: str, host: str, settings: ObservationProcessorSettings
) -> Dict[str, str]:
  """Env vars that switch a client to the observation processor service.

  Controller (``CONTROLLER_``) and Tracker service (``TRACKER_``) use the same
  names apart from the prefix.  The service runs plaintext
  (``OBSERVATION_PROCESSOR_INSECURE=1``), hence ``INSECURE``.
  """
  base = f"{prefix}_OBSERVATION_PROCESSOR"
  return {
      f"{prefix}_EXPERIMENTAL_OBSERVATION_PROCESSOR": "true",
      f"{base}_HOST":       host,
      f"{base}_PORT":       str(OBSERVATION_PROCESSOR_PORT),
      f"{base}_INSECURE":   "true",
      f"{base}_MODE":       settings.mode,
      f"{base}_TIMEOUT_MS": str(settings.timeout_ms),
  }


def wait_until(
    predicate: Callable[[], bool], timeout: float, interval: float, failure: str
) -> None:
  """Poll *predicate* until it returns true or *timeout* expires.

  Raises:
      RuntimeError: With message *failure* when the timeout expires.
  """
  deadline = time.monotonic() + timeout
  while not predicate():
    if time.monotonic() >= deadline:
      raise RuntimeError(failure)
    time.sleep(interval)


def free_port() -> int:
  """Return a free TCP port on localhost."""
  with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    return s.getsockname()[1]


def docker_host_gateway(docker_client, net_name: str) -> str:
  """Return the IP of the Docker host gateway for the given network."""
  info = docker_client.network.inspect(net_name)
  try:
    return info.ipam.config[0]["Gateway"]
  except (KeyError, IndexError, TypeError):
    return "host-gateway"


def manager_base_url(manager_name: str, manager_port: int) -> str:
  """Base URL of the mock Manager inside the Docker network."""
  return f"http://{manager_name}:{manager_port}"


def write_manager_auth(directory: Path) -> Path:
  """Write the mock Manager credentials file (``{"user", "password"}``) into *directory*.

  Shared by the Tracker service (``api_scene_loader.cpp``) and the
  observation processor service, which read the same format.
  """
  auth_file = Path(directory) / "manager_auth.json"
  write_json({"user": MOCK_MANAGER_USER, "password": MOCK_MANAGER_PASSWORD}, str(auth_file))
  return auth_file


def start_mock_manager(
    scene_config: Dict[str, Any],
    object_classes: Sequence[Dict[str, Any]] = (),
    run: Callable[[int, dict], None] = run_mock_manager,
) -> Tuple[threading.Thread, int]:
  """Start the mock Manager REST server on a free port in a daemon thread.

  The thread is daemonised so it stops when the process exits.

  Returns:
      (thread, port)
  """
  port = free_port()
  thread = threading.Thread(
      target=run,
      args=(port, {**scene_config, "object_classes": list(object_classes)}),
      daemon=True,
  )
  thread.start()
  return thread, port


def start_observation_processor_container(
    docker_client,
    image: str,
    *,
    name: str,
    net_name: str,
    manager_url: str,
    manager_host: Tuple[str, str],
    broker_name: str,
    auth_file: Path,
    auth_path: str,
    extra_volumes: Sequence[Tuple[str, str, str]] = (),
):
  """Start the observation processor service on the run network.

  REST (mock Manager) and MQTT (anonymous broker) are plaintext, so the root
  certificate is cleared.  gRPC is served plaintext too (the service uses TLS
  by default), so the clients set ``INSECURE``.  Readiness polling is short so
  the first client call does not wait for a refresh.

  Args:
      manager_url:  mock Manager REST API URL (``.../api/v1``).
      manager_host: (hostname, IP) of the mock Manager added to the container hosts.
      auth_file:    host path of the Manager credentials, mounted at *auth_path*.
      extra_volumes: further (host path, container path, mode) mounts.

  Returns:
      Running observation processor container.
  """
  envs: Dict[str, str] = {
      **NO_PROXY_ENVS,
      "OBSERVATION_PROCESSOR_REST_URL": manager_url,
      "OBSERVATION_PROCESSOR_AUTH": auth_path,
      "OBSERVATION_PROCESSOR_ROOTCERT": "",
      "OBSERVATION_PROCESSOR_INSECURE": "1",
      "OBSERVATION_PROCESSOR_BROKER": broker_name,
      "OBSERVATION_PROCESSOR_SERVICE_PORT": str(OBSERVATION_PROCESSOR_PORT),
      "OBSERVATION_PROCESSOR_READY_INTERVAL_SECONDS": "1",
  }
  return docker_client.run(
      image,
      name=name,
      networks=[net_name],
      add_hosts=[manager_host],
      envs=envs,
      volumes=[(str(auth_file), auth_path, "ro"), *extra_volumes],
      detach=True,
      remove=False,
  )


def wait_for_observation_processor(docker_client, ctr, timeout_s: float) -> None:
  """Block until the service reports SERVING (first warm-up succeeded).

  The probe runs inside the container: ``healthcheck.py`` of the image only
  checks liveness, not the readiness service.

  Raises:
      RuntimeError: If the service is not SERVING within *timeout_s*;
                    the container logs are printed first.
  """
  def _is_serving() -> bool:
    try:
      docker_client.execute(ctr, ["python3", "-c", OBSERVATION_PROCESSOR_HEALTH_PROBE])
      return True
    except Exception:
      return False

  try:
    wait_until(
        _is_serving, timeout_s, 0.5,
        f"Observation processor not SERVING after {timeout_s:.0f}s",
    )
  except RuntimeError:
    try:
      print(f"[ObservationProcessor] Observation processor logs:\n{ctr.logs()}")
    except Exception:
      pass
    raise


def stop_container(ctr, label: str = "container") -> None:
  """Stop and remove one container; failures are reported, not raised."""
  if ctr is None:
    return
  try:
    ctr.stop(time=5)
    ctr.remove()
  except Exception as exc:
    print(f"[Docker] Warning: {label} cleanup failed: {exc}")


@dataclass(frozen=True)
class ObservationProcessorSession:
  """Running observation processor service of ``observation_processor_session()``."""
  container: Any
  scene_id: str
  workspace: Path
  container_workspace: str


@contextmanager
def observation_processor_session(
    docker_client,
    scene_config: Dict[str, Any],
    settings: ObservationProcessorSettings,
    *,
    broker_image: str,
    workspace: Path,
    object_classes: Sequence[Dict[str, Any]] = (),
) -> Iterator[ObservationProcessorSession]:
  """Run the observation processor service alone, for clients that call it directly.

  Starts a private Docker network, the mock Manager (host thread), an anonymous
  broker (the service subscribes to database updates) and the service, waits
  until it is SERVING and yields it.  *workspace* is mounted read-only at
  ``ObservationProcessorSession.container_workspace``, so callers can pass
  files to commands they run in the container.  Everything is removed on exit.

  Raises:
      ValueError:   If *settings* has the service disabled.
      RuntimeError: If the service is not SERVING within ``settings.ready_timeout_s``.
  """
  if not settings.enabled:
    raise ValueError("observation_processor must be enabled")
  workspace = Path(workspace)
  workspace.mkdir(parents=True, exist_ok=True)
  run_id = uuid.uuid4().hex[:8]
  net_name = f"observation_processor_{run_id}"
  manager_name = f"observation_processor_manager_{run_id}"
  broker_name = f"observation_processor_broker_{run_id}"
  processor_name = f"observation_processor_{run_id}"

  docker_client.network.create(net_name)
  containers: List[Any] = []
  try:
    _, manager_port = start_mock_manager(scene_config, object_classes)
    conf_path = workspace / "mosquitto.conf"
    conf_path.write_text(MOSQUITTO_CONF)
    containers.append(docker_client.run(
        broker_image,
        name=broker_name,
        networks=[net_name],
        volumes=[(str(conf_path), "/mosquitto/config/mosquitto.conf", "ro")],
        detach=True,
        remove=False,
    ))
    auth_file = write_manager_auth(workspace)
    ctr = start_observation_processor_container(
        docker_client, settings.image,
        name=processor_name,
        net_name=net_name,
        manager_url=manager_base_url(manager_name, manager_port) + "/api/v1",
        manager_host=(manager_name, docker_host_gateway(docker_client, net_name)),
        broker_name=broker_name,
        auth_file=auth_file,
        auth_path=_SESSION_MANAGER_AUTH,
        extra_volumes=[(str(workspace), _SESSION_WORKSPACE, "ro")],
    )
    containers.append(ctr)
    print(f"[ObservationProcessor] Started {processor_name} ({settings.image}); waiting for SERVING")
    wait_for_observation_processor(docker_client, ctr, settings.ready_timeout_s)
    yield ObservationProcessorSession(
        container=ctr,
        scene_id=str(scene_config.get("uid") or scene_config["name"]),
        workspace=workspace,
        container_workspace=_SESSION_WORKSPACE,
    )
  finally:
    for ctr in reversed(containers):
      stop_container(ctr)
    try:
      docker_client.network.remove(net_name)
    except Exception as exc:
      print(f"[ObservationProcessor] Warning: network cleanup failed: {exc}")
