# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Generate deployment files (skill steps 2–6)."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

from deploy_inputs import load_inputs

DLSTREAMER_FOLDERS = ("model-proc-files", "mosquitto", "user_scripts")
FFMPEG_IMAGE = "linuxserver/ffmpeg:version-8.1-cli"
MEDIAMTX_IMAGE = "bluenviron/mediamtx:1.18.1"
# Keep in sync with controller/src/controller/time_chunking.py
MIN_CHUNKING_RATE_FPS = 1
MAX_CHUNKING_RATE_FPS = 100


def skill_dir_from_arg(value: Path) -> Path:
  path = value.resolve()
  if not (path / "assets" / "docker-compose-template.md").is_file():
    raise ValueError(f"Not a scenescape-setup skill directory: {path}")
  return path


def fetch_dlstreamer_assets(deploy_dir: Path) -> None:
  """Sparse-checkout pipeline support folders from the upstream repo."""
  dl_dir = deploy_dir / "dlstreamer-pipeline-server"
  gstplugins = dl_dir / "user_scripts" / "gstplugins"
  required_plugins = (
    "sscape_post_decode_timestamp_capture.py",
    "sscape_post_inference_data_publish.py",
    "sscape_policies.py",
    "sscape_3d_detector.py",
    "sscape_gst_log.py",
  )
  if all((gstplugins / name).is_file() for name in required_plugins):
    return

  tmp = deploy_dir / "_scenescape-tmp"
  if tmp.exists():
    shutil.rmtree(tmp)

  subprocess.run(
    [
      "git", "clone", "--filter=blob:none", "--sparse", "--branch", "main",
      "https://github.com/open-edge-platform/scenescape.git",
      str(tmp),
    ],
    check=True,
  )
  subprocess.run(["git", "sparse-checkout", "init", "--no-cone"], cwd=tmp, check=True)
  subprocess.run(
    [
      "git", "sparse-checkout", "set",
      "/dlstreamer-pipeline-server/model-proc-files",
      "/dlstreamer-pipeline-server/mosquitto",
      "/dlstreamer-pipeline-server/user_scripts",
    ],
    cwd=tmp,
    check=True,
  )

  dl_dir.mkdir(parents=True, exist_ok=True)
  repo_dl = tmp / "dlstreamer-pipeline-server"
  for folder in DLSTREAMER_FOLDERS:
    src = repo_dl / folder
    dst = dl_dir / folder
    if dst.exists():
      shutil.rmtree(dst)
    shutil.copytree(src, dst)
  shutil.rmtree(tmp)

  missing = [name for name in required_plugins if not (gstplugins / name).is_file()]
  if missing:
    raise FileNotFoundError(
      "Sparse checkout of user_scripts is missing required gstplugins: "
      + ", ".join(missing)
    )


def copy_skill_assets(skill_dir: Path, deploy_dir: Path) -> None:
  scripts_dst = deploy_dir / "scripts"
  scripts_dst.mkdir(parents=True, exist_ok=True)

  for pattern in ("*.py", "*.sh"):
    for src in (skill_dir / "scripts").glob(pattern):
      shutil.copy2(src, scripts_dst / src.name)

  for script in scripts_dst.glob("*.sh"):
    script.chmod(script.stat().st_mode | 0o111)


def copy_secrets_scripts(skill_dir: Path, deploy_dir: Path) -> None:
  secrets_dir = deploy_dir / "secrets"
  secrets_dir.mkdir(parents=True, exist_ok=True)
  for name in ("generate_secrets.sh", "openssl.cnf"):
    shutil.copy2(skill_dir / "assets" / name, secrets_dir / name)
  generate_secrets = secrets_dir / "generate_secrets.sh"
  generate_secrets.chmod(generate_secrets.stat().st_mode | 0o111)


def copy_controller_configs(skill_dir: Path, deploy_dir: Path) -> None:
  controller_dir = deploy_dir / "controller"
  controller_dir.mkdir(parents=True, exist_ok=True)
  for name in ("tracker-config.json", "reid-config.json"):
    shutil.copy2(skill_dir / "assets" / name, controller_dir / name)


def generate_docker_compose(skill_dir: Path, deploy_dir: Path) -> None:
  """Extract the ```yaml fenced block from the compose template and substitute
  ${SECRETSDIR}. Done in pure Python (no shell) since deploy_dir/secrets_dir are
  user-supplied paths and must never be interpolated into a shell command string."""
  template = skill_dir / "assets" / "docker-compose-template.md"
  secrets_dir = deploy_dir / "secrets"

  lines: list[str] = []
  in_block = False
  for line in template.read_text(encoding="utf-8").splitlines():
    if not in_block and line.strip() == "```yaml":
      in_block = True
      continue
    if in_block and line.strip() == "```":
      break
    if in_block:
      lines.append(line)

  if not lines:
    raise ValueError(f"No ```yaml fenced block found in {template}")

  compose_text = "\n".join(lines).replace("${SECRETSDIR}", str(secrets_dir)) + "\n"
  (deploy_dir / "docker-compose.yml").write_text(compose_text, encoding="utf-8")


def _run_ffprobe(video_path: Path, show_entries: str) -> str | None:
  """Run ffprobe for a single stream field; prefer host binary, else FFMPEG_IMAGE."""
  path = Path(video_path).resolve()
  if not path.is_file():
    return None

  ffprobe_args = [
    "-v", "error",
    "-select_streams", "v:0",
    "-show_entries", show_entries,
    "-of", "csv=p=0",
  ]
  commands = [
    ["ffprobe", *ffprobe_args, str(path)],
    [
      "docker", "run", "--rm", "--entrypoint", "/usr/local/bin/ffprobe",
      "-v", f"{path}:/probe{path.suffix}:ro",
      FFMPEG_IMAGE,
      *ffprobe_args,
      f"/probe{path.suffix}",
    ],
  ]
  for command in commands:
    try:
      result = subprocess.run(
        command, capture_output=True, text=True, check=False, timeout=60,
      )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
      continue
    lines = (result.stdout or "").strip().splitlines()
    if result.returncode == 0 and lines and lines[0].strip():
      return lines[0].strip()
  return None


def _parse_frame_rate(rate: str) -> float | None:
  """Parse ffprobe avg_frame_rate / r_frame_rate (e.g. '25/1', '30000/1001')."""
  value = rate.strip()
  if not value or value in ("0/0", "N/A"):
    return None
  try:
    if "/" in value:
      num_s, den_s = value.split("/", 1)
      den = float(den_s)
      if den == 0:
        return None
      fps = float(num_s) / den
    else:
      fps = float(value)
  except ValueError:
    return None
  return fps if fps > 0 else None


def chunk_fps_from_probed_rates(rates: list[float]) -> int:
  """Map probed file FPS values to a valid time_chunking_rate_fps."""
  if not rates:
    raise ValueError("rates must be non-empty")
  return min(MAX_CHUNKING_RATE_FPS, max(MIN_CHUNKING_RATE_FPS, int(round(max(rates)))))


def probe_video_codec(video_path: Path) -> str | None:
  """Return the primary video codec name (e.g. h264), or None if probing fails."""
  codec = _run_ffprobe(video_path, "stream=codec_name")
  return codec.lower() if codec else None


def probe_video_fps(video_path: Path) -> float | None:
  """Return average video FPS, or None if probing fails."""
  for entries in ("stream=avg_frame_rate", "stream=r_frame_rate"):
    raw = _run_ffprobe(video_path, entries)
    if raw is None:
      continue
    # csv may return "25/1" or "25/1," depending on stream tags; take first field.
    fps = _parse_frame_rate(raw.split(",", 1)[0])
    if fps is not None:
      return fps
  return None


def rtsp_video_encode_args(video_path: Path) -> str:
  """Choose ffmpeg output args for RTSP publish.

  H.264 sources use bitstream copy (same as Scenescape sample queuing-cams).
  Anything else is re-encoded to H.264 so the DL Streamer
  rtph264depay/h264parse/avdec_h264 pipeline still works.
  """
  codec = probe_video_codec(Path(video_path))
  if codec in ("h264", "avc", "avc1"):
    return "-c copy"
  return "-c:v libx264 -preset veryfast -an"


def apply_file_source_tracker_defaults(deploy_dir: Path, payload: dict) -> None:
  """Align time_chunking_rate_fps with the highest probed file FPS.

  File-backed inputs often run well below the shipped default of 10 Hz (e.g. 2 FPS
  recordings). Leaving the default makes the tracker extrapolate between sparse
  detections. Still overridable later via tuning-tracker.md.
  """
  if payload.get("source_type") != "file":
    return

  video_paths = list(payload.get("video_paths") or [])
  rates: list[float] = []
  failed: list[str] = []
  for video_path in video_paths:
    fps = probe_video_fps(Path(video_path))
    if fps is not None:
      rates.append(fps)
    else:
      failed.append(str(video_path))

  if failed:
    print(
      f"WARN: could not probe FPS for {len(failed)}/{len(video_paths)} video(s): "
      f"{', '.join(failed)}",
      file=sys.stderr,
    )

  if not rates:
    print(
      "WARN: could not probe video FPS; leaving time_chunking_rate_fps at default",
      file=sys.stderr,
    )
    return

  probed_max = max(rates)
  chunk_fps = chunk_fps_from_probed_rates(rates)
  cfg_path = deploy_dir / "controller" / "tracker-config.json"
  cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
  previous = cfg.get("time_chunking_rate_fps")
  cfg["time_chunking_rate_fps"] = chunk_fps
  cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
  clamp_note = ""
  if int(round(probed_max)) > MAX_CHUNKING_RATE_FPS:
    clamp_note = f" (clamped to max {MAX_CHUNKING_RATE_FPS})"
  print(
    f"Set time_chunking_rate_fps={chunk_fps}{clamp_note} "
    f"(was {previous}; probed max file FPS={probed_max:.4g})"
  )


def generate_video_file_override(deploy_dir: Path, payload: dict) -> None:
  """When Step 1 inputs are local video files (payload["source_type"] == "file"),
  write docker-compose.override.yml with a local RTSP re-streamer (mediamtx + ffmpeg)
  that loops each file so the rest of the deployment (pipeline generation, RTSP
  validation, proxy bypass) treats it exactly like a live camera pointed at
  rtsp://mediaserver:8554/<camera_id>. docker compose auto-merges *.override.yml
  files with docker-compose.yml, so no other orchestration changes are required.
  See references/video-file-publishing.md (override/publish) and
  references/video-file-input.md (Step 1 file inputs)."""
  override_path = deploy_dir / "docker-compose.override.yml"
  if payload.get("source_type") != "file":
    if override_path.exists():
      override_path.unlink()
    return

  camera_ids = payload["camera_ids"]
  video_paths = payload["video_paths"]

  # One ffmpeg publisher per camera. A single process with multiple libx264 outputs
  # tends to die with Broken pipe against MediaMTX; per-camera isolation matches
  # the stability of Scenescape's sample path while still allowing re-encode.
  publisher_blocks = []
  for camera_id, video_path in zip(camera_ids, video_paths):
    container_path = f"/videos/{camera_id}{Path(video_path).suffix}"
    encode_args = rtsp_video_encode_args(Path(video_path))
    command = (
      f"-nostdin -re -stream_loop -1 -i {container_path} "
      f"-map 0:v {encode_args} -f rtsp -rtsp_transport tcp "
      f"rtsp://mediaserver:8554/{camera_id}"
    )
    # Compose service names must stay DNS-safe; camera_ids already forbid '/'.
    service_name = f"video-file-{camera_id}"
    publisher_blocks.append(
      f"  {service_name}:\n"
      f"    image: {FFMPEG_IMAGE}\n"
      f"    command: {command}\n"
      "    volumes:\n"
      f"      - {video_path}:{container_path}:ro\n"
      "    networks:\n"
      "      scenescape:\n"
      "    depends_on:\n"
      "      - mediaserver\n"
      "    restart: always\n"
    )

  publishers_block = "\n".join(publisher_blocks)
  spdx_file_copyright = "SPDX-FileCopyrightText"
  spdx_license_identifier = "SPDX-License-Identifier"

  override_path.write_text(
    f"# {spdx_file_copyright}: (C) 2026 Intel Corporation\n"
    f"# {spdx_license_identifier}: Apache-2.0\n"
    "#\n"
    "# Generated because Step 1 inputs were local video files instead of live RTSP\n"
    "# cameras. Loops each file through a local RTSP server (mediamtx) so the rest of\n"
    "# the deployment is unchanged from the live-camera path. docker compose\n"
    "# auto-merges this file with docker-compose.yml; no -f flag is needed.\n"
    "# H.264 sources use -c copy; other codecs are re-encoded with libx264.\n"
    "\n"
    "networks:\n"
    "  scenescape:\n"
    "\n"
    "services:\n"
    "  mediaserver:\n"
    f"    image: {MEDIAMTX_IMAGE}\n"
    "    networks:\n"
    "      scenescape:\n"
    "        aliases:\n"
    "          - mediaserver\n"
    "    restart: always\n"
    "\n"
    f"{publishers_block}",
    encoding="utf-8",
  )


def load_payload_for_bootstrap(
  deploy_dir: Path,
  inputs_file: Path | None,
  from_deploy_inputs: bool,
) -> dict | None:
  """Best-effort load of the full deploy-inputs.json payload (including source_type/
  video_paths for file-based deployments). Returns None when inputs were provided as
  bare --camera-ids/--streams args, which carry no video-file metadata."""
  if inputs_file is not None:
    return json.loads(inputs_file.read_text(encoding="utf-8"))
  if from_deploy_inputs:
    return load_inputs(deploy_dir)
  return None


def generate_secrets_and_env(
  deploy_dir: Path,
  skill_dir: Path,
  no_proxy_hosts: list[str],
  version: str | None = None,
) -> None:
  subprocess.run(
    ["bash", "generate_secrets.sh"],
    cwd=deploy_dir / "secrets",
    check=True,
  )

  # Always include internal service hostnames for proxy bypass
  internal_hosts = [
    "broker.scenescape.intel.com",
    ".scenescape.intel.com",
  ] + no_proxy_hosts

  cmd = [
    sys.executable,
    str(skill_dir / "scripts" / "write_deployment_env.py"),
    "--deploy-dir", str(deploy_dir),
    "--skill-dir", str(skill_dir),
  ]
  if version:
    cmd.extend(["--version", version])
  for host in internal_hosts:
    cmd.extend(["--append-no-proxy", host])

  subprocess.run(cmd, check=True)


def main() -> None:
  parser = argparse.ArgumentParser(description="Bootstrap Scenescape deployment files (steps 2–6)")
  parser.add_argument("--deploy-dir", required=True, type=Path)
  parser.add_argument("--skill-dir", required=True, type=Path)
  parser.add_argument("--inputs-file", type=Path, help="deploy-inputs.json from Step 1")
  parser.add_argument("--from-deploy-inputs", action="store_true", help="Read deploy-inputs.json in deploy-dir")
  parser.add_argument(
    "--version",
    help="Image tag written as VERSION in the Compose env file under deploy_dir "
         "(default: stable release from write_deployment_env.py)",
  )
  parser.add_argument("--camera-ids", nargs="+", metavar="CAMERA_ID")
  parser.add_argument("--streams", nargs="+", metavar="RTSP_URL")
  args = parser.parse_args()

  deploy_dir = args.deploy_dir.resolve()
  skill_dir = skill_dir_from_arg(args.skill_dir)
  deploy_dir.mkdir(parents=True, exist_ok=True)

  if not args.inputs_file and not args.from_deploy_inputs and not (args.camera_ids and args.streams):
    raise SystemExit("provide --inputs-file, --from-deploy-inputs, or both --camera-ids and --streams")

  fetch_dlstreamer_assets(deploy_dir)
  copy_skill_assets(skill_dir, deploy_dir)
  copy_secrets_scripts(skill_dir, deploy_dir)
  copy_controller_configs(skill_dir, deploy_dir)
  generate_docker_compose(skill_dir, deploy_dir)

  payload = load_payload_for_bootstrap(deploy_dir, args.inputs_file, args.from_deploy_inputs)
  if payload is not None:
    generate_video_file_override(deploy_dir, payload)
    apply_file_source_tracker_defaults(deploy_dir, payload)

  adapt_script = Path(__file__).resolve().parent / "adapt_pipeline_config.py"
  adapt_cmd = [
    sys.executable, str(adapt_script),
    "--deploy-dir", str(deploy_dir),
    "--from-deploy-inputs",
  ]
  if args.inputs_file:
    adapt_cmd = [
      sys.executable, str(adapt_script),
      "--deploy-dir", str(deploy_dir),
      "--inputs-file", str(args.inputs_file),
    ]
  elif args.camera_ids and args.streams:
    adapt_cmd = [
      sys.executable, str(adapt_script),
      "--deploy-dir", str(deploy_dir),
      "--camera-ids", *args.camera_ids,
      "--streams", *args.streams,
    ]

  adapt = subprocess.run(adapt_cmd, check=True, capture_output=True, text=True)
  no_proxy_hosts = []
  for line in adapt.stdout.splitlines():
    if line.startswith("no_proxy_hosts="):
      no_proxy_hosts = [h for h in line.split("=", 1)[1].split(",") if h]
  generate_secrets_and_env(deploy_dir, skill_dir, no_proxy_hosts, version=args.version)

  # Re-assert public-cert modes even when generate_secrets already ran — keeps
  # older deploy dirs / partial resumes readable by non-host UIDs.
  ensure = subprocess.run(
    [
      sys.executable,
      str(skill_dir / "scripts" / "ensure_secret_perms.py"),
      "--deploy-dir", str(deploy_dir),
    ],
    check=True,
    capture_output=True,
    text=True,
  )
  if ensure.stdout.strip():
    print(ensure.stdout.strip())

  print(f"Bootstrap complete: {deploy_dir}")


if __name__ == "__main__":
  main()
