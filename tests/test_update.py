"""`zen-harness update`, run through the CLI with a stand-in `uv` and a throwaway home folder,
so the tests never upgrade the real install. No Zen needed."""
import os
import socket
import subprocess
import sys

import pytest

from conftest import ROOT

SKILL = (ROOT / "src/zen_harness/SKILL.md").read_text()
# Only names the daemon socket here; no browser can listen on a port this high.
PORT = str(100000 + os.getpid())


@pytest.fixture
def home(tmp_path):
    return tmp_path / "home"


@pytest.fixture
def update(tmp_path, home):
    """Run `zen-harness update`. The stand-in uv logs its arguments and exits with `uv_exit`."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    home.mkdir(exist_ok=True)
    uv = bin_dir / "uv"
    uv.write_text('#!/bin/sh\necho "$@" >> "$UV_LOG"\nexit "$UV_EXIT"\n')
    uv.chmod(0o755)

    def run(uv_exit=0, path=str(bin_dir)):
        env = {**os.environ, "HOME": str(home), "PATH": path, "UV_LOG": str(tmp_path / "uv.log"),
               "UV_EXIT": str(uv_exit), "ZH_CONFIG": str(tmp_path / "none.toml"),
               "ZH_WORKSPACE": str(tmp_path / "ws"), "ZH_PORT": PORT}
        p = subprocess.run([sys.executable, "-m", "zen_harness.run", "update"], env=env, capture_output=True, text=True)
        log = tmp_path / "uv.log"
        return p, (log.read_text().splitlines() if log.exists() else [])
    return run


def installed_skill(home, skills=".claude/skills", text="an old skill\n"):
    path = home / skills / "zen-harness/SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(text)
    return path


def test_update_upgrades_with_uv_then_refreshes_each_installed_skill(update, home):
    claude, agents = installed_skill(home), installed_skill(home, ".agents/skills", SKILL)
    p, uv_calls = update()
    assert p.returncode == 0, p.stderr
    assert uv_calls == ["tool upgrade zen-harness"]
    assert claude.read_text() == SKILL and f"skill refreshed: {claude}" in p.stdout
    assert f"skill is current: {agents}" in p.stdout
    assert not (home / ".codex").exists()  # a skill is never installed where there was none
    assert "session is open" not in p.stdout


def test_update_says_how_to_install_the_skill_when_none_is_installed(update, home):
    p, _ = update()
    assert p.returncode == 0, p.stderr
    assert "no installed skill found" in p.stdout and "zen-harness skill >" in p.stdout
    assert not (home / ".claude").exists()


def test_update_stops_with_uvs_exit_code_when_the_upgrade_fails(update, home):
    claude = installed_skill(home)
    p, uv_calls = update(uv_exit=2)
    assert p.returncode == 2 and uv_calls == ["tool upgrade zen-harness"]
    assert claude.read_text() == "an old skill\n"


def test_update_without_uv_says_what_to_do(update, home, tmp_path):
    claude = installed_skill(home)
    p, uv_calls = update(path=str(tmp_path / "empty"))
    assert p.returncode == 1 and "needs uv" in p.stderr and uv_calls == []
    assert claude.read_text() == "an old skill\n"


def test_update_says_an_open_session_keeps_its_version(update, home):
    from zen_harness import config, runfiles
    sock = runfiles.daemon_socket(config.Config(port=int(PORT)))
    daemon = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        daemon.bind(str(sock))
        daemon.listen()
        p, _ = update()
    finally:
        daemon.close()
        sock.unlink(missing_ok=True)
    assert p.returncode == 0, p.stderr
    assert "session is open" in p.stdout and "zen-harness stop" in p.stdout
