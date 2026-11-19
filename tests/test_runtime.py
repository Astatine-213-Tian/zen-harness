"""remote_mode = "runtime": start remote control inside a running Zen without the automation flag,
and turn it off again."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import FIXTURE, PORT, kill_profile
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


def test_runtime_start_has_no_automation_flag(tmp_path, env):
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
    off = runfiles.off_switch(config.Config(port=int(port)))
    cli = [sys.executable, "-m", "zen_harness.run"]
    held = None

    try:
        runtime.wait_for_socket(sock, 30)
        rdp = runtime.RDP(sock)
        assert rdp.evaluate(rdp.console(), MOVE_PORT_JS.format(port=port)) == "moved"
        assert rdp.evaluate(rdp.console(), BACK_DOOR_JS.format(path=json.dumps(str(back)))) == "open"
        rdp.close()
        held = runtime.RDP(back)
        out = runtime.start(sock, off)
        assert out["marionette"] > 0 and "marionetteError" not in out
        assert out.get("offSwitch"), out
        assert not sock.exists()
        snippet = f"new_tab({FIXTURE!r}); wait_for_load(); print(js('navigator.webdriver'))"
        p = subprocess.run(cli, input=snippet, env=e, capture_output=True, text=True, timeout=120)
        assert p.stdout.strip() == "False", p.stderr
        doctor = subprocess.run([*cli, "doctor"], env=e, capture_output=True, text=True).stdout
        assert "via Marionette" in doctor

        # `stop` turns it off again, without DevTools: not under an open session, then fully.
        assert runtime.stop(off) == "busy"
        assert connection.listener(int(port)) == "bidi"
        p = subprocess.run([*cli, "stop"], env=e, capture_output=True, text=True, check=True)
        assert "remote control turned off in Zen" in p.stdout
        assert connection.listener(int(port)) is None and not off.exists()
        assert not sock.exists()  # no DevTools socket was opened for it
        p = subprocess.run([*cli, "stop"], env=e, capture_output=True, text=True, check=True)
        assert p.stdout.strip() == "no session" and not p.stderr
        # And it can be turned on again.
        assert held.evaluate(held.console(), REOPEN_JS.format(path=json.dumps(str(sock)))) == "open"
        assert runtime.start(sock, off).get("offSwitch")
        p = subprocess.run(cli, input=snippet, env=e, capture_output=True, text=True, timeout=120)
        assert p.stdout.strip() == "False", p.stderr
    finally:
        subprocess.run([*cli, "stop"], env=e, capture_output=True)
        if held:
            held.close()
        back.unlink(missing_ok=True)
        off.unlink(missing_ok=True)
        zen.terminate()
        kill_profile(profile)
