"""remote_mode = "runtime": turn remote control on inside a running Zen, without the
automation flag (navigator.webdriver stays false, no automation prefs).

Firefox can start its Remote Agent at runtime (`startAtRuntime({isBrowserAutomation:
false})`), but Zen has no button for it yet. So the harness asks the running Zen to
open a DevTools server on a private Unix socket (`--start-debugger-server`, forwarded
to the running instance), evaluates the start call through it, and closes it again.
"""
import json
import os
import re
import socket
import subprocess
import time
from pathlib import Path

from . import runfiles
from .config import Config

# Firefox hard-codes the runtime Remote Agent to 9222 and quits the browser if it's busy.
RUNTIME_PORT = 9222
REQUIRED_PREFS = (
    "remote.experimental.dynamicstart.enabled",  # allows starting the Remote Agent at runtime
    "devtools.chrome.enabled",                   # DevTools may evaluate browser-level code
    "devtools.debugger.remote-enabled",          # --start-debugger-server is honoured
)

# Marionette starts too, on any free port: a busy port would also make Firefox quit.
# OFF_SWITCH is evaluated in a sandbox of its own so it outlives the window DevTools ran this in.
START_JS = """(async () => {
  const { RemoteAgent } = ChromeUtils.importESModule("chrome://remote/content/components/RemoteAgent.sys.mjs");
  const { Marionette } = ChromeUtils.importESModule("chrome://remote/content/components/Marionette.sys.mjs");
  const out = { bidi: RemoteAgent.running ? "running" : await RemoteAgent.startAtRuntime({ isBrowserAutomation: false }) };
  if (!Marionette.running) {
    const P = "marionette.port", had = Services.prefs.prefHasUserValue(P), old = had && Services.prefs.getIntPref(P);
    Services.prefs.setIntPref(P, 0);
    try { out.marionette = await Marionette.startAtRuntime({ isBrowserAutomation: false }); }
    catch (e) { out.marionetteError = String(e); }
    finally { had ? Services.prefs.setIntPref(P, old) : Services.prefs.clearUserPref(P); }
  }
  if (out.bidi > 0) {
    try {
      const sandbox = Components.utils.Sandbox(Services.scriptSecurityManager.getSystemPrincipal(),
                                               { wantGlobalProperties: ["ChromeUtils"] });
      Components.utils.evalInSandbox("(" + OFF_SWITCH + ")", sandbox)(OFF_SOCKET);
      out.offSwitch = true;
    } catch (e) { out.offSwitchError = String(e); }
  }
  return JSON.stringify(out);
})()"""

# Left inside Zen by a runtime start: a Unix socket in the harness's private folder that does one
# thing when connected to, turn remote control off again, so `zen-harness stop` needs no DevTools
# connection (and no "Incoming connection" prompt). It only exists for a remote control the
# harness started, answers "busy" while a session is open (stopping the Remote Agent would end
# another tool's session too), and goes away once remote control is off.
OFF_SWITCH_JS = """(path) => {
  const { RemoteAgent } = ChromeUtils.importESModule("chrome://remote/content/components/RemoteAgent.sys.mjs");
  const { Marionette } = ChromeUtils.importESModule("chrome://remote/content/components/Marionette.sys.mjs");
  const { setTimeout } = ChromeUtils.importESModule("resource://gre/modules/Timer.sys.mjs");
  const Cc = Components.classes, Ci = Components.interfaces;
  const file = Cc["@mozilla.org/file/local;1"].createInstance(Ci.nsIFile);
  file.initWithPath(path);
  if (file.exists()) file.remove(false);
  const server = Cc["@mozilla.org/network/server-socket;1"].createInstance(Ci.nsIServerSocket);
  server.initWithFilename(file, 0o600, 4);
  const turnOff = async () => {
    if (!RemoteAgent.isDynamicStartRunning) return "not-runtime";
    // A session that was just stopped is released a moment later.
    for (let i = 0; RemoteAgent.webDriverBiDi?.session && i < 15; i++) await new Promise(r => setTimeout(r, 200));
    if (RemoteAgent.webDriverBiDi?.session) return "busy";
    if (Marionette.isDynamicStartRunning) await Marionette.stopAtRuntime();
    await RemoteAgent.stopAtRuntime();
    return "off";
  };
  server.asyncListen({
    onSocketAccepted(_, transport) {
      turnOff().catch(e => "error: " + e).then(state => {
        try {
          const reply = transport.openOutputStream(Ci.nsITransport.OPEN_BLOCKING, 0, 0);
          reply.write(state + "\\n", state.length + 1);
          reply.close();
        } catch (e) {}
        transport.close(Components.results.NS_OK);
        if (state == "off" || state == "not-runtime") {
          server.close();
          try { file.remove(false); } catch (e) {}
        }
      });
    },
    onStopListening() {},
  });
}"""

CLOSE_JS = """(() => {
  const L = ChromeUtils.importESModule("resource://devtools/shared/loader/DistinctSystemPrincipalLoader.sys.mjs", { global: "shared" });
  const me = {};
  try { L.useDistinctSystemPrincipalLoader(me).require("resource://devtools/server/devtools-server.js").DevToolsServer.closeAllSocketListeners(); }
  finally { L.releaseDistinctSystemPrincipalLoader(me); }
  return "closed";
})()"""


class BootstrapError(RuntimeError):
    pass


def devtools_socket() -> Path:
    return runfiles.devtools_socket()


def missing_prefs(profile: Path):
    """Required prefs not set to true in the profile's prefs.js or user.js."""
    text = ""
    for name in ("prefs.js", "user.js"):
        p = Path(profile) / name
        if p.exists():
            text += p.read_text(errors="replace")
    return [n for n in REQUIRED_PREFS
            if not re.search(r'user_pref\("' + re.escape(n) + r'",\s*true\);', text)]


def prefs_help(missing) -> str:
    lines = "\n".join(f"    {n} = true" for n in missing)
    return ("remote_mode = \"runtime\" needs these Zen settings once. Open about:config in Zen, "
            "search each name and set it:\n" + lines)


class RDP:
    """Just enough of Firefox's DevTools protocol to evaluate code in the browser process."""

    def __init__(self, path, timeout=60.0):
        self.s = socket.socket(socket.AF_UNIX)
        self.s.settimeout(timeout)  # a DevTools "Allow connection?" prompt may be waiting for the user
        self.s.connect(str(path))
        self.buf = b""
        self.recv()  # root greeting

    def send(self, packet):
        data = json.dumps(packet).encode()
        self.s.sendall(str(len(data)).encode() + b":" + data)

    def recv(self):
        while b":" not in self.buf:
            chunk = self.s.recv(65536)
            if not chunk:
                raise ConnectionError("DevTools connection closed (refused in Zen?)")
            self.buf += chunk
        size, rest = self.buf.split(b":", 1)
        while len(rest) < int(size):
            chunk = self.s.recv(65536)
            if not chunk:
                raise ConnectionError("DevTools connection closed mid-message")
            rest += chunk
        self.buf = rest[int(size):]
        return json.loads(rest[:int(size)])

    def request(self, packet):
        self.send(packet)
        while True:
            r = self.recv()
            if r.get("from") == packet["to"]:
                if "error" in r:
                    raise BootstrapError(f"{r['error']}: {r.get('message', '')}")
                return r

    def console(self):
        process = self.request({"to": "root", "type": "getProcess", "id": 0})["processDescriptor"]["actor"]
        return self.request({"to": process, "type": "getTarget"})["process"]["consoleActor"]

    def evaluate(self, actor, text):
        rid = self.request({"to": actor, "type": "evaluateJSAsync", "text": text,
                            "mapped": {"await": True}})["resultID"]
        while True:
            m = self.recv()
            if m.get("type") == "evaluationResult" and m.get("resultID") == rid:
                if m.get("exceptionMessage"):
                    raise BootstrapError(m["exceptionMessage"])
                return m.get("result")

    def close(self):
        self.s.close()


def debugger_args(sock: Path) -> list:
    return ["--start-debugger-server", str(sock)]


def request_debugger(cfg: Config, profile: Path, sock: Path, timeout=15.0):
    """Ask the running Zen for a DevTools server on `sock` (the flag is forwarded to it)."""
    runfiles.private_dir(sock.parent)
    sock.unlink(missing_ok=True)
    subprocess.run([cfg.zen_path, "--profile", str(profile), *debugger_args(sock)],
                   capture_output=True, timeout=timeout)
    wait_for_socket(sock, timeout)


def wait_for_socket(sock: Path, timeout, failed=lambda: ""):
    """Wait for Zen's DevTools socket; `failed()` returns why Zen gave up, to stop waiting early."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if sock.exists():
            return
        if why := failed():
            raise BootstrapError(why)
        time.sleep(0.2)
    raise BootstrapError("Zen did not open its DevTools socket; check the three about:config settings, "
                        "and that Zen is not headless (a running headless Zen ignores forwarded flags)")


def start(sock: Path, off_socket: Path, timeout=30.0) -> dict:
    """Connect over DevTools, start the Remote Agent (and Marionette) at runtime and leave the
    off switch on `off_socket`, close DevTools."""
    start_js = (START_JS.replace("OFF_SWITCH", json.dumps(OFF_SWITCH_JS))
                .replace("OFF_SOCKET", json.dumps(str(off_socket))))
    rdp = RDP(sock)
    try:
        actor = rdp.console()
        deadline = time.time() + timeout
        while True:
            try:
                out = json.loads(rdp.evaluate(actor, start_js))
                break
            except BootstrapError as e:  # the window may still be starting up
                if time.time() > deadline or "starting up" not in str(e) and "no window" not in str(e):
                    raise
                time.sleep(0.5)
        try:
            rdp.evaluate(actor, CLOSE_JS)
        except (BootstrapError, OSError):
            pass
    finally:
        rdp.close()
        sock.unlink(missing_ok=True)
    if out.get("bidi") == -1:
        raise BootstrapError("Zen refused to start remote control at runtime; "
                            "is remote.experimental.dynamicstart.enabled true?")
    return out


def stop(off_socket: Path, timeout=10.0) -> str:
    """Turn remote control off through the off switch start() left in Zen. Returns "off", "busy"
    (a session is still open, so it stays on), "not-runtime" (it was already off), or "" when
    there is no switch: the harness didn't turn remote control on, or that Zen has quit."""
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(timeout)
            s.connect(str(off_socket))
            reply = b""
            while not reply.endswith(b"\n") and (chunk := s.recv(256)):
                reply += chunk
    except (FileNotFoundError, ConnectionRefusedError):
        off_socket.unlink(missing_ok=True)  # left by a Zen that has quit
        return ""
    state = reply.decode(errors="replace").strip()
    if state not in ("off", "busy", "not-runtime"):
        raise BootstrapError(state or "Zen closed the off switch without answering")
    return state
