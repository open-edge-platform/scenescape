# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import os
import sys
import time
from selenium.webdriver import Firefox
from selenium.webdriver.firefox.service import Service
from selenium.webdriver.firefox.options import Options
from selenium.common.exceptions import (NoSuchElementException, TimeoutException,
                                        WebDriverException)
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.by import By
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common import utils
from pathlib import Path
from shutil import which
import subprocess

MAX_RETRIES = 5
RETRY_DELAY = 30
PAGE_LOAD_TIMEOUT = 30
LOGIN_BUTTON_TIMEOUT = 30
LOGIN_FORM_TIMEOUT = 30
# geckodriver startup retries: Selenium's own ~30s /status budget is not
# configurable, so retrying is the only way to absorb a slow or unlucky start.
DRIVER_START_ATTEMPTS = 3
DRIVER_START_RETRY_DELAY = 5

def _is_real_executable(binary):
  # geckodriver cannot launch shell-script wrappers (e.g. the snap launcher at
  # /usr/bin/firefox), so require a real ELF/Mach-O executable, not a script.
  try:
    with open(binary, "rb") as f:
      header = f.read(2)
  except OSError:
    return False
  return header != b"#!"

def _validate_firefox(binary):
  result = subprocess.run([binary, "--version"], capture_output=True, text=True)
  if result.returncode != 0 or "Firefox" not in result.stdout + result.stderr:
    raise RuntimeError(f"Invalid Firefox binary: {binary}")

def _find_firefox_binary():
  candidates = [
    os.environ.get("FIREFOX_BIN"),
    "/usr/lib/firefox-esr/firefox-esr",
    "/usr/lib/firefox/firefox",
    "/usr/bin/firefox",
    "/usr/bin/firefox-esr",
    which("firefox-esr"),
    which("firefox"),
  ]

  for candidate in candidates:
    if not candidate:
      continue
    p = Path(candidate)
    # Debian/Ubuntu firefox-esr package: /usr/bin/firefox-esr -> firefox.sh;
    # the real ELF lives beside the wrapper.
    if p.is_dir():
      for name in ("firefox-esr", "firefox"):
        nested = p / name
        if nested.is_file() and nested.stat().st_mode & 0o111 and _is_real_executable(nested):
          return str(nested)
      continue
    if p.is_file() and p.stat().st_mode & 0o111 and _is_real_executable(p):
      return str(p)

  raise RuntimeError(
    "No valid Firefox executable found. Checked firefox/firefox-esr in PATH "
    "and common system locations."
  )

def _find_geckodriver():
  candidates = [
    os.environ.get("GECKODRIVER_BIN"),
    str(Path(sys.executable).parent / "geckodriver"),
    which("geckodriver"),
  ]

  for candidate in candidates:
    if not candidate:
      continue
    p = Path(candidate).resolve()
    # Prefer a real binary over snap wrappers when both appear on PATH.
    if "/snap/" in str(p):
      continue
    if p.is_file() and p.stat().st_mode & 0o111:
      return str(p)

  raise RuntimeError(
    "geckodriver not found. Run 'make setup-tests' to install it."
  )

class _LoopbackService(Service):
  """geckodriver service pinned to the IPv4 loopback address."""

  @property
  def service_url(self):
    return f"http://127.0.0.1:{self.port}"

  def is_connectable(self):
    return utils.is_url_connectable(self.port, host="127.0.0.1")

def _start_driver(browser, options, driver_path, attempts=DRIVER_START_ATTEMPTS):
  """Start geckodriver, retrying transient startup failures."""

  log_dir = Path(os.environ.get("GECKODRIVER_LOG_DIR", "/tmp"))
  log_dir.mkdir(parents=True, exist_ok=True)
  last_error = None
  for attempt in range(1, attempts + 1):
    log_path = log_dir / f"geckodriver-{os.getpid()}-{attempt}.log"
    service = _LoopbackService(driver_path, log_output=str(log_path))
    try:
      Firefox.__init__(browser, options=options, service=service)
      return
    except WebDriverException as exc:
      last_error = exc
      try:
        service.stop()
      except Exception:
        pass
      tail = ""
      try:
        tail = "".join(log_path.read_text(errors="replace").splitlines(True)[-20:])
      except OSError:
        pass
      print(f"geckodriver start attempt {attempt}/{attempts} failed: {exc}\n"
            f"--- geckodriver log tail ({log_path}) ---\n{tail}")
      if attempt < attempts:
        time.sleep(DRIVER_START_RETRY_DELAY)
  raise last_error

class Browser(Firefox):
  def __init__(self, headless=True, webgl=False):
    # Remove proxy settings safely
    for key in list(os.environ):
      if 'proxy' in key.lower():
        os.environ.pop(key, None)


    # Make headless explicit for Firefox in CI.
    if headless:
      os.environ["MOZ_HEADLESS"] = "1"
    else:
      os.environ.pop("MOZ_HEADLESS", None)

    # Force Mesa software rendering (llvmpipe/swrast) so a WebGL context can be
    # created even when the runner has no GPU.
    if webgl:
      os.environ["LIBGL_ALWAYS_SOFTWARE"] = "1"
      os.environ.setdefault("GALLIUM_DRIVER", "llvmpipe")

    options = Options()
    if headless:
      options.add_argument("--headless")

    options.add_argument("--width=1080")
    options.add_argument("--height=1920")
    options.set_preference("webgl.disabled", not webgl)
    options.set_preference("media.hardware-video-decoding.enabled", False)
    options.set_preference("gfx.webrender.software", True)
    options.set_preference("network.proxy.type", 0)

    binary = _find_firefox_binary()
    _validate_firefox(binary)
    options.binary_location = binary

    options.add_argument("--window-size=1080,1920")
    # Resolve Scenescape service hostnames to loopback inside the Firefox process.
    # This applies to geckodriver subprocess, which is unaffected by the Python-level
    # socket.getaddrinfo patch in conftest.py.
    _host_aliases = [
      "broker.scenescape.intel.com",
      "web.scenescape.intel.com",
      "autocalibration.scenescape.intel.com",
      "reid.scenescape.intel.com",
    ]
    options.set_preference("network.dns.localDomains", ",".join(_host_aliases))
    _start_driver(self, options, _find_geckodriver())
    self.set_page_load_timeout(PAGE_LOAD_TIMEOUT)

  def getPage(self, url, expected_title, retries=MAX_RETRIES, delay=RETRY_DELAY):
    '''
    Will load the page at <url> and check to see if the title
    matches. Returns True/False.
    '''

    print("Fetching page")
    retry = 0
    success = False
    while True:
      try:
        self.get(url)
        print(self.title)
        if self.title == expected_title:
          success = True
          break
      except WebDriverException as e:
        print("Fetch error")

      retry += 1
      if retry >= retries:
        print(f"Failed to get page from server after {retry} tries")
        break
      time.sleep(delay)

    return success

  def login(self, user, password, weburl, retries=MAX_RETRIES, delay=RETRY_DELAY):
    '''
    Tries to log in using the provided user & password. Returns
    True/False. If unable to find form fields or error message,
    raises an exception.
    '''
    success = False
    retry = 0
    while True:
      try:
        self.get(weburl)
      except WebDriverException as e:
        print("Fetch error")
      else:
        try:
          # The React sign-in form mounts after the page's bootstrap fetch.
          field = WebDriverWait(self, LOGIN_FORM_TIMEOUT).until(
            EC.presence_of_element_located((By.ID, "username")))
        except TimeoutException:
          print("Sign-in form never appeared")
        else:
          field.clear()
          field.send_keys(user)
          field = self.find_element(By.ID, "password")
          field.clear()
          field.send_keys(password)

          try:
            button = WebDriverWait(self, LOGIN_BUTTON_TIMEOUT).until(
              EC.element_to_be_clickable((By.ID, "login-submit")))
          except TimeoutException:
            print("Sign-in button never became clickable")
          else:
            button.click()

            try:
              # Browse list pages render the legacy navbar; workspace pages
              # (scenes home, scene detail) set body.ss-workspace-chrome and
              # render no navbar, so accept either as the logged-in marker.
              WebDriverWait(self, LOGIN_BUTTON_TIMEOUT).until(
                EC.presence_of_element_located(
                  (By.CSS_SELECTOR, "ul.navbar-nav, body.ss-workspace-chrome")))
              success = True
              break
            except TimeoutException:
              try:
                self.find_element(By.CSS_SELECTOR, "ul.errorlist")
                print("Invalid user/password")
              except NoSuchElementException:
                print("Couldn't find login status")

      retry += 1
      if retry >= retries:
        print("Failed to login after", retry, "tries")
        break
      time.sleep(delay)

    return success

  def setViewportSize(self, width, height):
    window_size = self.execute_script("""
        return [window.outerWidth - window.innerWidth + arguments[0],
          window.outerHeight - window.innerHeight + arguments[1]];
        """, width, height)
    return self.set_window_size(*window_size)

  def actionChains(self):
    return ActionChains(self)

  def find_elements_with_wait(self, by, value, timeout=10):
    return WebDriverWait(self, timeout).until(
      EC.presence_of_all_elements_located((by, value))
    )
