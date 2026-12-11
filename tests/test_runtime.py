"""remote_mode = "runtime": start remote control inside a running Zen without the automation flag,
and turn it off and on again."""
import contextlib
import json
import os
import socket
import socketserver
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from conftest import FIXTURE, PORT, kill_profile, skips_update_processing
from zen_harness import config, connection, runfiles, runtime

PREFS = "".join(f'user_pref("{n}", true);\n' for n in runtime.REQUIRED_PREFS)
# Headless tests can't click prompts.
NO_PROMPTS = ('user_pref("remote.experimental.dynamicstart.prompt.enabled", false);\n'
              'user_pref("devtools.debugger.prompt-connection", false);\n')
# Test-only: runtime start always binds 9222, which a real browser may hold; move it.
MOVE_PORT_JS = """(() => {{ const {{ HttpServer }} = ChromeUtils.importESModule("chrome://remote/content/server/httpd.sys.mjs");
  const o = HttpServer.prototype._start;
  HttpServer.prototype._start = function (p, h, d) {{ return o.call(this, p == 9222 ? {port} : p, h, d); }};
  return "moved"; }})()"""
# Test-only: a running headless Zen ignores a forwarded --start-debugger-server, so the test
# reopens the DevTools socket itself (REOPEN_JS). It does that over a back door: a second DevTools
# socket the server doesn't count as a listener, so the harness's close leaves it open.
DEVTOOLS_JS = """const L = ChromeUtils.importESModule("resource://devtools/shared/loader/DistinctSystemPrincipalLoader.sys.mjs", {{ global: "shared" }});
  const loader = L.useDistinctSystemPrincipalLoader({{}});
  const {{ DevToolsServer }} = loader.require("resource://devtools/server/devtools-server.js");
  const {{ SocketListener }} = loader.require("resource://devtools/shared/security/socket.js");"""
BACK_DOOR_JS = "(() => {{ " + DEVTOOLS_JS + """
  const listener = new SocketListener({{ addSocketListener() {{}}, removeSocketListener() {{}} }}, {{ portOrPath: {path} }});
  listener.on("accepted", transport => DevToolsServer._onConnection(transport, null, false, null));
  listener.open();
  return "open"; }})()"""
REOPEN_JS = "(() => {{ " + DEVTOOLS_JS + """
  new SocketListener(DevToolsServer, {{ portOrPath: {path} }}).open();
  return "open"; }})()"""


def test_missing_prefs_and_help(tmp_path):
    assert runtime.missing_prefs(tmp_path) == list(runtime.REQUIRED_PREFS)
    (tmp_path / "prefs.js").write_text('user_pref("devtools.chrome.enabled", true);\n'
                                       'user_pref("devtools.debugger.remote-enabled", false);\n')
    missing = runtime.missing_prefs(tmp_path)
    assert missing == ["remote.experimental.dynamicstart.enabled", "devtools.debugger.remote-enabled"]
    assert "about:config" in runtime.prefs_help(missing)


def test_runtime_mode_explains_setup(tmp_path):
    cfg = config.Config(remote_mode="runtime", port=9399, profile=str(tmp_path))
    with pytest.raises(connection.ConnectError, match="port 9222"):
        connection.connect(cfg)
    cfg = config.Config(remote_mode="runtime", port=9222, profile=str(tmp_path))
    if connection.listener(9222) is None:  # don't assume anything about a real browser on 9222
        with pytest.raises(connection.ConnectError, match="about:config"):
            connection.connect(cfg)


@contextlib.contextmanager
def fake_switch(path, answer):
    """Stands in for the switch inside Zen: answers every command with `answer`. Yields the
    commands it got."""
    got = []

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            got.append(self.rfile.readline().decode().strip())
            self.wfile.write(answer.encode() + b"\n")

    path.unlink(missing_ok=True)
    with socketserver.UnixStreamServer(str(path), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield got
        finally:
            server.shutdown()
            path.unlink(missing_ok=True)


@contextlib.contextmanager
def open_port(port):
    """A listener that hangs up on every connection, which is all connection.listener needs
    to take it for Zen's remote control."""
    class Server(socketserver.TCPServer):
        allow_reuse_address = True

    with Server(("127.0.0.1", port), socketserver.BaseRequestHandler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield
        finally:
            server.shutdown()


def runtime_cfg(tmp_path, monkeypatch, port):
    """Runtime mode on a test port (Firefox fixes the real one to 9222), its profile set up."""
    monkeypatch.setattr(runtime, "RUNTIME_PORT", port)
    (tmp_path / "user.js").write_text(PREFS)
    return config.Config(remote_mode="runtime", port=port, profile=str(tmp_path), workspace=str(tmp_path / "ws"))


def test_switch_turns_remote_control_on_without_devtools(tmp_path, monkeypatch):
    port = int(PORT) + 21
    cfg = runtime_cfg(tmp_path, monkeypatch, port)
    switch = runfiles.remote_switch(cfg)
    monkeypatch.setattr(runtime, "request_debugger", lambda *a, **k: pytest.fail("opened DevTools"))
    with fake_switch(switch, json.dumps({"bidi": port, "marionette": 1})) as got, open_port(port):
        assert connection.start_runtime(cfg, tmp_path, running=True) == connection.session_url(cfg)
    assert got == ["on"]
    # What Zen itself refuses is final: DevTools would be refused the same, after a prompt.
    with fake_switch(switch, '{"bidi": -1}'):
        with pytest.raises(connection.ConnectError, match="dynamicstart"):
            connection.start_runtime(cfg, tmp_path, running=True)
    with fake_switch(switch, "error: Error: no window available"):
        with pytest.raises(connection.ConnectError, match="no window available"):
            connection.start_runtime(cfg, tmp_path, running=True)


def test_without_a_switch_devtools_turns_remote_control_on(tmp_path, monkeypatch):
    cfg = runtime_cfg(tmp_path, monkeypatch, int(PORT) + 21)
    switch = runfiles.remote_switch(cfg)

    def devtools(*args, **kwargs):
        raise runtime.BootstrapError("DevTools asked")
    monkeypatch.setattr(runtime, "request_debugger", devtools)
    switch.unlink(missing_ok=True)
    with pytest.raises(connection.ConnectError, match="DevTools asked"):
        connection.start_runtime(cfg, tmp_path, running=True)
    # A socket left behind by a Zen that has quit counts as no switch.
    with socket.socket(socket.AF_UNIX) as left:
        left.bind(str(switch))
    try:
        with pytest.raises(connection.ConnectError, match="DevTools asked"):
            connection.start_runtime(cfg, tmp_path, running=True)
        assert runtime.stop(switch) == ""
    finally:
        switch.unlink()


def test_asking_a_running_zen_for_devtools_skips_update_processing(tmp_path):
    # The Zen that forwards the flag goes on to start when the running one doesn't take it.
    fake = tmp_path / "zen"
    fake.write_text('#!/bin/sh\nenv > "$0.env"\nfor last; do :; done\ntouch "$last"\n')
    fake.chmod(0o755)
    sock = tmp_path / "run" / "devtools.sock"
    runtime.request_debugger(config.Config(zen_path=str(fake)), tmp_path, sock)
    assert f"{connection.SKIP_UPDATE_ENV}=1" in (tmp_path / "zen.env").read_text().splitlines()


def test_runtime_start_has_no_automation_flag(tmp_path, env, monkeypatch):
    port = str(int(PORT) + 20)
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "user.js").write_text(PREFS + NO_PROMPTS)
    sock = Path(f"/tmp/zen-harness-{os.getuid()}") / f"devtools-test-{port}.sock"
    sock.parent.mkdir(mode=0o700, exist_ok=True)
    sock.unlink(missing_ok=True)
    back = sock.with_name(f"devtools-test-{port}-back.sock")
    back.unlink(missing_ok=True)
    zen = subprocess.Popen([env.get("ZH_ZEN_PATH", config.Config().zen_path), "--profile", str(profile), "--headless",
                            *runtime.debugger_args(sock)], env={**os.environ, "MOZ_HEADLESS": "1"},
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    e = {**env, "ZH_PORT": port, "ZH_PROFILE": str(profile), "ZH_WORKSPACE": str(tmp_path / "ws"),
         "ZH_REMOTE_MODE": "runtime"}
    cfg = config.Config(remote_mode="runtime", port=int(port), profile=str(profile), workspace=str(tmp_path / "ws"))
    switch = runfiles.remote_switch(cfg)
    cli = [sys.executable, "-m", "zen_harness.run"]
    held = None

    try:
        runtime.wait_for_socket(sock, 30)
        assert skips_update_processing(profile)
        rdp = runtime.RDP(sock)
        assert rdp.evaluate(rdp.console(), MOVE_PORT_JS.format(port=port)) == "moved"
        assert rdp.evaluate(rdp.console(), BACK_DOOR_JS.format(path=json.dumps(str(back)))) == "open"
        rdp.close()
        held = runtime.RDP(back)
        out = runtime.start(sock, switch)
        assert out["marionette"] > 0 and "marionetteError" not in out
        assert out.get("switch"), out
        assert not sock.exists()
        snippet = f"new_tab({FIXTURE!r}); wait_for_load(); print(js('navigator.webdriver'))"
        p = subprocess.run(cli, input=snippet, env=e, capture_output=True, text=True, timeout=120)
        assert p.stdout.strip() == "False", p.stderr
        doctor = subprocess.run([*cli, "doctor"], env=e, capture_output=True, text=True).stdout
        assert "via Marionette" in doctor

        # `stop` turns it off again, without DevTools: not under an open session, then fully.
        assert runtime.stop(switch) == "busy"
        assert connection.listener(int(port)) == "bidi"
        p = subprocess.run([*cli, "stop"], env=e, capture_output=True, text=True, check=True)
        assert "remote control turned off in Zen" in p.stdout
        assert connection.listener(int(port)) is None and switch.exists()
        assert not sock.exists()  # no DevTools socket was opened for it
        p = subprocess.run([*cli, "stop"], env=e, capture_output=True, text=True, check=True)
        assert p.stdout.strip() == "no session" and not p.stderr

        # The switch turns it on again, still without DevTools.
        monkeypatch.setattr(runtime, "RUNTIME_PORT", int(port))  # this Zen's was moved off 9222
        assert connection.start_runtime(cfg, profile, running=True) == connection.session_url(cfg)
        assert not sock.exists()
        p = subprocess.run(cli, input=snippet, env=e, capture_output=True, text=True, timeout=120)
        assert p.stdout.strip() == "False", p.stderr
        doctor = subprocess.run([*cli, "doctor"], env=e, capture_output=True, text=True).stdout
        assert "via Marionette" in doctor
        p = subprocess.run([*cli, "stop"], env=e, capture_output=True, text=True, check=True)
        assert "remote control turned off in Zen" in p.stdout

        # With the switch's socket gone (cleared out of /tmp, say), DevTools leaves a new one.
        switch.unlink()
        assert held.evaluate(held.console(), REOPEN_JS.format(path=json.dumps(str(sock)))) == "open"
        assert runtime.start(sock, switch).get("switch")
        p = subprocess.run(cli, input=snippet, env=e, capture_output=True, text=True, timeout=120)
        assert p.stdout.strip() == "False", p.stderr
    finally:
        subprocess.run([*cli, "stop"], env=e, capture_output=True)
        if held:
            held.close()
        back.unlink(missing_ok=True)
        switch.unlink(missing_ok=True)
        zen.terminate()
        kill_profile(profile)
