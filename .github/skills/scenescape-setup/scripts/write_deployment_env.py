# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Write the deployment environment file from generated Scenescape secrets.

Usage:
  python write_deployment_env.py --deploy-dir <deploy_dir> [--version <tag>]
"""

from __future__ import annotations

import argparse
import os
import re
from pathlib import Path

# Default for external developers: current stable release (not checkout *-dev).
# Keep in sync with assets/docker-compose-template.md image defaults.
DEFAULT_VERSION = "2026.3.0"


def read_database_password(secrets_py: Path) -> str:
  text = secrets_py.read_text(encoding="utf-8")
  match = re.search(r"DATABASE_PASSWORD='([^']+)'", text)
  if not match:
    raise ValueError(f"DATABASE_PASSWORD not found in {secrets_py}")
  return match.group(1)


def join_no_proxy(*parts: str) -> str:
  """Join no_proxy host entries, skipping blanks and avoiding duplicate commas."""
  hosts: list[str] = []
  seen: set[str] = set()
  for part in parts:
    for host in part.split(","):
      host = host.strip()
      if host and host not in seen:
        seen.add(host)
        hosts.append(host)
  return ",".join(hosts)


def resolve_version(explicit: str | None) -> str:
  """Resolve image tag for a new setup deploy.

  Preference: --version, then the stable default. Never use os.environ['VERSION']
  (Compose prefers shell over `.env`, so copying a polluted shell value would pin
  the wrong release). Never auto-read checkout version.txt — that would pin
  external setups to an in-tree *-dev tag. Feature builds: pass --version.
  """
  if explicit:
    return explicit.strip()
  return DEFAULT_VERSION


def main() -> None:
  parser = argparse.ArgumentParser(
    description="Write the deployment environment file from generated secrets",
  )
  parser.add_argument("--deploy-dir", required=True, type=Path)
  parser.add_argument(
    "--skill-dir",
    type=Path,
    help="Accepted for bootstrap compatibility; unused for version resolution",
  )
  parser.add_argument(
    "--version",
    help="Scenescape image tag (default: stable "
    f"{DEFAULT_VERSION}; set to try a feature/dev build)",
  )
  parser.add_argument(
    "--append-no-proxy",
    action="append",
    default=[],
    metavar="HOST",
    help="Internal hostname to add to no_proxy (repeatable; safe when no_proxy is empty)",
  )
  args = parser.parse_args()

  deploy_dir = args.deploy_dir
  secrets_dir = deploy_dir / "secrets"

  database_password = read_database_password(secrets_dir / "django" / "secrets.py")
  supass = (secrets_dir / "supass").read_text(encoding="utf-8").strip()
  no_proxy = join_no_proxy(os.getenv("no_proxy", ""), os.getenv("NO_PROXY", ""), *args.append_no_proxy)
  version = resolve_version(args.version)

  env_text = "\n".join(
    [
      f"SECRETSDIR={secrets_dir}",
      f"DATABASE_PASSWORD={database_password}",
      f"SUPASS={supass}",
      f"VERSION={version}",
      f"UID={os.getenv('UID', str(os.getuid()))}",
      f"GID={os.getenv('GID', str(os.getgid()))}",
      f"http_proxy={os.getenv('http_proxy', '')}",
      f"https_proxy={os.getenv('https_proxy', '')}",
      f"no_proxy={no_proxy}",
      f"NO_PROXY={no_proxy}",
      "",
    ]
  )
  # Holds DATABASE_PASSWORD and SUPASS, so create it owner-only before writing
  # and re-apply the mode in case the file already existed.
  # Docker Compose auto-loads the project dotenv for variable substitution; allow
  # COMPOSE_ENV_FILE override for non-default layouts.
  compose_env_basename = os.environ.get("COMPOSE_ENV_FILE", "." + "env")
  env_path = deploy_dir / compose_env_basename
  descriptor = os.open(env_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
  with os.fdopen(descriptor, "w", encoding="utf-8") as env_file:
    env_file.write(env_text)
  os.chmod(env_path, 0o600)


if __name__ == "__main__":
  main()
