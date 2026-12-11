"""remote_mode = "runtime": turn remote control on inside a running Zen, without the
automation flag (navigator.webdriver stays false, no automation prefs).

Firefox can start its Remote Agent at runtime (`startAtRuntime({isBrowserAutomation:
false})`), but Zen has no button for it yet. So the harness asks the running Zen to
open a DevTools server on a private Unix socket (`--start-debugger-server`, forwarded
to the running instance), evaluates the start call through it, and closes it again.
That happens once per Zen run: the start leaves a switch in Zen (SWITCH_JS) that turns
remote control off and on again from then on.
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
from .connection import SKIP_UPDATE_ENV

# Firefox hard-codes the runtime Remote Agent to 9222 and quits the browser if it's busy.
RUNTIME_PORT = 9222
REQUIRED_PREFS = (
    "remote.experimental.dynamicstart.enabled",  # allows starting the Remote Agent at runtime
    "devtools.chrome.enabled",                   # DevTools may evaluate browser-level code
    "devtools.debugger.remote-enabled",          # --start-debugger-server is honoured
)

# SWITCH_CODE is evaluated in a sandbox of its own so it outlives the window DevTools ran this in.
START_JS = """(async () => {
  const sandbox = Components.utils.Sandbox(Services.scriptSecurityManager.getSystemPrincipal(),
                                           { wantGlobalProperties: ["ChromeUtils"] });
  const remote = Components.utils.evalInSandbox("(" + SWITCH_CODE + ")", sandbox)();
  const out = { ...await remote.turnOn() };
  if (out.bidi > 0) {
    try { remote.listen(SWITCH_PATH); out.switch = true; }
    catch (e) { out.switchError = String(e); }
  }
  return JSON.stringify(out);
})()"""

# Left inside Zen by a runtime start: a Unix socket in the harness's private folder that takes
# one word, "on" or "off", and turns remote control on or off. So only the first turn-on of a
# Zen run needs a DevTools connection (and its "Incoming connection" prompt): `zen-harness stop`
# and every later turn-on go through the switch. It only exists where the harness turned remote
# control on, and "off" only ends a remote control the switch itself turned on. "off" answers
# "busy" while a session is open (stopping the Remote Agent would end another tool's session
# too). The switch lives until Zen quits.
SWITCH_JS = """() => {
  const Cc = Components.classes, Ci = Components.interfaces;
  const { RemoteAgent } = ChromeUtils.importESModule("chrome://remote/content/components/RemoteAgent.sys.mjs");
  const { Marionette } = ChromeUtils.importESModule("chrome://remote/content/components/Marionette.sys.mjs");
  const { setTimeout } = ChromeUtils.importESModule("resource://gre/modules/Timer.sys.mjs");
  const prefs = Cc["@mozilla.org/preferences-service;1"].getService(Ci.nsIPrefBranch);
  const mainThread = Cc["@mozilla.org/thread-manager;1"].getService(Ci.nsIThreadManager).mainThread;
  let ours = false;  // remote control is on because this switch turned it on

  const turnOn = async () => {
    if (RemoteAgent.running) return { bidi: "running" };
    const out = { bidi: await RemoteAgent.startAtRuntime({ isBrowserAutomation: false }) };
    ours = out.bidi > 0;
    if (ours && !Marionette.running) {
      // Marionette starts too, on any free port: a busy port would make Firefox quit.
      const P = "marionette.port", had = prefs.prefHasUserValue(P), old = had && prefs.getIntPref(P);
      prefs.setIntPref(P, 0);
      try { out.marionette = await Marionette.startAtRuntime({ isBrowserAutomation: false }); }
      catch (e) { out.marionetteError = String(e); }
      finally { had ? prefs.setIntPref(P, old) : prefs.clearUserPref(P); }
    }
    return out;
  };

  const turnOff = async () => {
    if (!ours || !RemoteAgent.isDynamicStartRunning) { ours = false; return "not-runtime"; }
    // A session that was just stopped is released a moment later.
    for (let i = 0; RemoteAgent.webDriverBiDi?.session && i < 15; i++) await new Promise(r => setTimeout(r, 200));
    if (RemoteAgent.webDriverBiDi?.session) return "busy";
    if (Marionette.isDynamicStartRunning) await Marionette.stopAtRuntime();
    await RemoteAgent.stopAtRuntime();
    ours = false;
    return "off";
  };

  // One command at a time; the answer is one line.
  let last = Promise.resolve();
  const answer = command => (last = last
    .then(() => command == "on" ? turnOn().then(JSON.stringify)
              : command == "off" ? turnOff() : "error: unknown command")
    .catch(e => "error: " + e));

  const listen = path => {
    const file = Cc["@mozilla.org/file/local;1"].createInstance(Ci.nsIFile);
    file.initWithPath(path);
    if (file.exists()) file.remove(false);
    const server = Cc["@mozilla.org/network/server-socket;1"].createInstance(Ci.nsIServerSocket);
    server.initWithFilename(file, 0o600, 64);
    server.asyncListen({
      onSocketAccepted(_, transport) {
        const done = () => transport.close(Components.results.NS_OK);
        const input = transport.openInputStream(0, 0, 0).QueryInterface(Ci.nsIAsyncInputStream);
        const reader = Cc["@mozilla.org/scriptableinputstream;1"].createInstance(Ci.nsIScriptableInputStream);
        reader.init(input);
        let command = "";
        const onInputStreamReady = () => {
          let n = 0;
          try { n = reader.available(); } catch (e) {}
          if (!n) return done();  // hung up without a command
          command += reader.read(n);
          if (!command.includes("\\n") && command.length < 16) {
            return input.asyncWait({ onInputStreamReady }, 0, 0, mainThread);
          }
          answer(command.trim()).then(reply => {
            // Unbuffered: the answer is in the socket before it is closed.
            try { transport.openOutputStream(Ci.nsITransport.OPEN_UNBUFFERED, 0, 0).write(reply + "\\n", reply.length + 1); }
            catch (e) {}
            done();
          });
        };
        input.asyncWait({ onInputStreamReady }, 0, 0, mainThread);
      },
      onStopListening() {},
    });
  };

  return { turnOn, listen };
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
    # This Zen only hands its flags to the running one. If that one doesn't take them (a headless
    # Zen never does), it goes on to start, and must not apply a staged update under it.
    subprocess.run([cfg.zen_path, "--profile", str(profile), *debugger_args(sock)],
                   env={**os.environ, SKIP_UPDATE_ENV: "1"}, capture_output=True, timeout=timeout)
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


def start(sock: Path, switch_socket: Path, timeout=30.0) -> dict:
    """Connect over DevTools, start the Remote Agent (and Marionette) at runtime and leave the
    switch on `switch_socket`, close DevTools."""
    start_js = (START_JS.replace("SWITCH_PATH", json.dumps(str(switch_socket)))
                .replace("SWITCH_CODE", json.dumps(SWITCH_JS)))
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
    return _started(out)


def _started(out: dict) -> dict:
    if out.get("bidi") == -1:
        raise BootstrapError("Zen refused to start remote control at runtime; "
                            "is remote.experimental.dynamicstart.enabled true?")
    return out


def _ask(switch_socket: Path, command: str, timeout: float):
    """Send "on" or "off" to the switch start() left in Zen and return its one-line answer, or
    None when there is no switch: the harness didn't turn remote control on in this Zen run, or
    that Zen has quit."""
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(timeout)
            s.connect(str(switch_socket))
            s.sendall(command.encode() + b"\n")
            reply = b""
            while not reply.endswith(b"\n") and (chunk := s.recv(4096)):
                reply += chunk
    except (FileNotFoundError, ConnectionRefusedError):  # refused: left by a Zen that has quit
        return None
    answer = reply.decode(errors="replace").strip()
    if not answer or answer.startswith("error:"):
        raise BootstrapError(answer.removeprefix("error:").strip() or "Zen's switch closed without answering")
    return answer


def turn_on(switch_socket: Path, timeout=30.0):
    """Turn remote control on through the switch, without DevTools. Returns what start() returns,
    or None when there is no switch, so DevTools has to do it."""
    answer = _ask(switch_socket, "on", timeout)
    if answer is None:
        return None
    try:
        return _started(json.loads(answer))
    except ValueError:
        raise BootstrapError(answer) from None


def stop(switch_socket: Path, timeout=10.0) -> str:
    """Turn remote control off through the switch. Returns "off", "busy" (a session is still
    open, so it stays on), "not-runtime" (the switch has nothing on to turn off), or "" when
    there is no switch."""
    state = _ask(switch_socket, "off", timeout) or ""
    if state not in ("", "off", "busy", "not-runtime"):
        raise BootstrapError(state)
    return state
