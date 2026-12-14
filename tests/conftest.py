"""Integration tests run real snippets through the CLI against a headless Zen
on a throwaway profile (the local stand-in for the user's browser)."""
import importlib.util
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from zen_harness.connection import SKIP_UPDATE_ENV

# The suite starts Zen from the app the user's own Zen runs from. Every process it starts
# inherits this, so none of those Zens applies a staged update under the user's Zen.
os.environ[SKIP_UPDATE_ENV] = "1"

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = (ROOT / "tests/fixtures/page.html").as_uri()
# Override to run several test sessions side by side.
PORT = os.environ.get("ZH_TEST_PORT", "9345")
# Never Marionette's default 2828, which a real Firefox may hold.
MARIONETTE_PORT = str(int(PORT) - 6500)


def daemon_pids(port=PORT):
    """Pids of zen-harness daemons connected to Zen on `port`, so other runs' daemons are left alone."""
    def pids(cmd):
        return set(subprocess.run(cmd, capture_output=True, text=True).stdout.split())
    return [int(p) for p in pids(["pgrep", "-f", "zen_harness.daemon"])
            & pids(["lsof", "-nP", "-t", f"-iTCP@127.0.0.1:{port}", "-sTCP:ESTABLISHED"])]


def profile_pids(profile):
    """Pids of the Zen started on `profile`."""
    out = subprocess.run(["pgrep", "-f", "--", f"--profile {profile}"], capture_output=True, text=True).stdout
    return [int(pid) for pid in out.split()]


def kill_profile(profile):
    for pid in profile_pids(profile):
        os.kill(pid, signal.SIGTERM)


def skips_update_processing(profile):
    """True if the Zen running `profile` was started with SKIP_UPDATE_ENV set."""
    from zen_harness.connection import skips_updates
    pids = profile_pids(profile)
    assert pids, f"no Zen is running {profile}"
    return all(skips_updates(pid) for pid in pids)


@pytest.fixture(scope="session")
def env():
    tmp = Path(tempfile.mkdtemp(prefix="zh-test-"))
    (tmp / "profile").mkdir()
    e = {**os.environ, "ZH_CONFIG": str(tmp / "none.toml"), "ZH_WORKSPACE": str(tmp / "ws"),
         "ZH_PROFILE": str(tmp / "profile"), "ZH_PORT": PORT, "ZH_HEADLESS": "1",
         "ZH_MARIONETTE_PORT": MARIONETTE_PORT}
    yield e
    subprocess.run([sys.executable, "-m", "zen_harness.run", "stop"], env=e, capture_output=True)
    kill_profile(tmp / "profile")
    # A dying Zen keeps the port for a moment; a run started right after would attach to it.
    from zen_harness.connection import listener
    deadline = time.time() + 15
    while listener(int(PORT)) and time.time() < deadline:
        time.sleep(0.2)


@pytest.fixture(scope="session")
def site():
    """Base URL of the fixture server: http pages, cookies, downloads, a JSON API.
    The same server under http://localhost:<port> is a second origin."""
    spec = importlib.util.spec_from_file_location("fixture_server", ROOT / "tests/fixtures/server.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    server, base = mod.start()
    yield base
    server.shutdown()


@pytest.fixture
def dead_url():
    """An address nothing listens at, so loading it fails with a refused connection."""
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{s.getsockname()[1]}/"


@pytest.fixture
def zh(env):
    """Run a snippet; return stdout. Raises with stderr on a non-zero exit."""
    def run(code, check=True):
        p = subprocess.run([sys.executable, "-m", "zen_harness.run"], input=code, env=env,
                           capture_output=True, text=True, timeout=120)
        if check and p.returncode:
            raise AssertionError(f"snippet failed ({p.returncode}):\n{p.stderr}")
        return p.stdout.strip() if check else p
    return run


@pytest.fixture
def page(zh):
    """A fresh fixture tab controlled by the harness."""
    zh(f"new_tab({FIXTURE!r}); wait_for_load()")
    return zh


@pytest.fixture
def at(zh, site):
    """Open a fixture page from the server in a fresh controlled tab: at("forms.html")."""
    def open_page(path):
        zh(f"new_tab({site + '/' + path!r}); wait_for_load()")
        return zh
    return open_page


@pytest.fixture
def allow_foreground(env, monkeypatch):
    """Let snippets in this test use in_front() / new_window() (off by default)."""
    monkeypatch.setitem(env, "ZH_FOREGROUND", "allow")
