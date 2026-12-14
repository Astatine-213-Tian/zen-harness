"""Find a Zen that accepts WebDriver BiDi, or start one, and return its session URL.

The harness attaches to whatever is listening on the configured port, whichever
profile that is. `profile` only matters when Zen has to be (re)started.
"""
import configparser
import http.client
import json
import os
import shlex
import socket
import subprocess
import time
from pathlib import Path

from . import runfiles
from .config import Config

BUNDLE_ID = "app.zen-browser.zen"
PREF_LINE = 'user_pref("remote.prefs.recommended", false);'
# Prefs Firefox applies over the profile's when started with --marionette. A busy marionette.port
# makes Zen quit at startup, so launches ask for `marionette_port` (default 0: any free port).
MARIONETTE_PREFS_ENV = "MOZ_MARIONETTE_PREF_STATE_ACROSS_RESTARTS"
# A Zen that starts applies the update Zen has downloaded and staged. That replaces the app's
# files under every Zen still running from it, and those can load no new page until they are
# restarted. With this set, a start leaves the update where it is (Gecko 154 and later).
SKIP_UPDATE_ENV = "MOZ_DISABLE_UPDATE_PROCESSING"


class ConnectError(RuntimeError):
    """Raised with a message that tells the user exactly how to fix it."""


def session_url(cfg: Config) -> str:
    return f"ws://127.0.0.1:{cfg.port}/session"


def listener(port: int):
    """'bidi', 'cdp' (a Chromium browser holds the port) or None (nothing listening)."""
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
    except OSError:
        return None
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        conn.request("GET", "/json/version")
        status = conn.getresponse().status
        conn.close()
    except (OSError, http.client.HTTPException):
        return "bidi"
    return "cdp" if status == 200 else "bidi"


def resolve_profile(cfg: Config) -> Path:
    """Profile directory for `cfg.profile`: a path, a profile name, or empty for Zen's default."""
    if cfg.profile and ("/" in cfg.profile or cfg.profile.startswith("~")):
        path = Path(cfg.profile).expanduser()
        if not path.is_dir():
            raise ConnectError(f"profile directory not found: {path}")
        return path
    root = Path(cfg.zen_data_dir).expanduser()
    ini = configparser.ConfigParser(interpolation=None)
    ini.optionxform = str
    if not ini.read(root / "profiles.ini"):
        raise ConnectError(f"no profiles.ini in {root}; set `profile` to a profile directory")

    def to_path(section):
        p = ini[section]["Path"]
        return root / p if ini[section].get("IsRelative", "1") == "1" else Path(p)

    profiles = [s for s in ini.sections() if s.startswith("Profile")]
    if cfg.profile:
        for s in profiles:
            if ini[s].get("Name") == cfg.profile:
                return to_path(s)
        names = ", ".join(ini[s].get("Name", "?") for s in profiles)
        raise ConnectError(f"no Zen profile named {cfg.profile!r}; available: {names}")
    # The profile Zen opens from the Dock: the install default, else the Default=1 profile.
    for s in ini.sections():
        if s.startswith("Install") and ini[s].get("Default"):
            return root / ini[s]["Default"]
    for s in profiles:
        if ini[s].get("Default") == "1":
            return to_path(s)
    raise ConnectError("could not tell which Zen profile is the default; set `profile`")


def zen_pids(cfg: Config):
    """Pids of the Zen main processes running from the app at `cfg.zen_path`."""
    out = subprocess.run(["ps", "-axo", "pid=,comm="], capture_output=True, text=True).stdout
    pids = []
    for line in out.splitlines():
        pid, _, comm = line.strip().partition(" ")
        if comm.strip() == cfg.zen_path:
            pids.append(int(pid))
    return pids


def running_zen(cfg: Config):
    """[(pid, profile_dir or None)] for each running Zen main process."""
    return [(pid, _profile_of(pid)) for pid in zen_pids(cfg)]


def skips_updates(pid: int) -> bool:
    """Whether the Zen `pid` has SKIP_UPDATE_ENV in its environment. Such a Zen applies no update,
    also not after "Restart to update", until it is quit and opened again."""
    out = subprocess.run(["ps", "-Eww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout
    prefix = SKIP_UPDATE_ENV + "="
    # Gecko reads an empty value as not set.
    return any(word.startswith(prefix) and word != prefix for word in out.split())


def _profile_of(pid: int):
    out = subprocess.run(["lsof", "-Fn", "-p", str(pid)], capture_output=True, text=True).stdout
    for line in out.splitlines():
        if line.startswith("n") and line.endswith("/.parentlock"):
            return Path(line[1:]).parent
    return None


def read_active_port(profile):
    """The port Marionette wrote to the profile's MarionetteActivePort file at startup, or None."""
    try:
        text = (Path(profile) / "MarionetteActivePort").read_text().strip()
    except OSError:
        return None
    return int(text) if text.isdigit() and 0 < int(text) < 65536 else None


def parse_lsof_ports(text):
    """Ports from `lsof -Fn` output lines such as `n127.0.0.1:2828`."""
    return {int(line.rsplit(":", 1)[1]) for line in text.splitlines()
            if line.startswith("n") and line.rsplit(":", 1)[-1].isdigit()}


def listening_pid(cfg: Config):
    """Pid of the process listening on `cfg.port`, or None."""
    out = subprocess.run(["lsof", "-nP", f"-iTCP:{cfg.port}", "-sTCP:LISTEN", "-t"],
                         capture_output=True, text=True).stdout.split()
    return int(out[0]) if out else None


def marionette_port(cfg: Config):
    """Marionette port of the Zen listening on `cfg.port`, or None if it runs without --marionette."""
    pid = listening_pid(cfg)
    if pid is None:
        return None
    profile = _profile_of(pid)
    port = read_active_port(profile) if profile else None
    if port is None:
        return None
    # The file outlives a crash, so only trust it if that same process listens there.
    listening = subprocess.run(["lsof", "-nP", "-a", "-p", str(pid), "-iTCP", "-sTCP:LISTEN", "-Fn"],
                               capture_output=True, text=True).stdout
    return port if port in parse_lsof_ports(listening) else None


def _ini_value(path, section, key):
    ini = configparser.ConfigParser(interpolation=None, strict=False)
    ini.optionxform = str
    try:
        ini.read(path)  # a missing file reads as empty
    except (configparser.Error, UnicodeDecodeError):
        return None
    return ini.get(section, key, fallback=None)


def running_build(compatibility_ini):
    """The build of the Zen that last started on a profile, so the one running on it now:
    "<version>_<build id>", from LastVersion in the profile's compatibility.ini. None if unknown."""
    last = _ini_value(compatibility_ini, "Compatibility", "LastVersion")
    return last.split("/")[0] if last else None


def updated_while_running(running, application_ini):
    """(running, installed) when a running Zen is not the build installed now, e.g.
    ("1.24.3b", "1.26b"); None when it is, or when either side is unknown.

    `running` is "<version>_<build id>": what the live session reports, or running_build() of
    the profile. An update that replaces Zen's files under a running Zen leaves it unable to
    start the processes that load pages, until it restarts. File times are a weaker signal:
    they say when the update was built or downloaded, not when it replaced the files."""
    version = _ini_value(application_ini, "App", "Version")
    build = _ini_value(application_ini, "App", "BuildID")
    if not (running and version and build) or running == f"{version}_{build}":
        return None
    ran, _, ran_build = running.rpartition("_")
    if ran and ran != version:
        return ran, version
    return f"{ran or version} build {ran_build}", f"{version} build {build}"


def installed_ini(cfg: Config) -> Path:
    """application.ini of the Zen at `cfg.zen_path`: in the app bundle's Resources on macOS,
    elsewhere beside the binary."""
    binary = Path(cfg.zen_path)
    bundled = binary.parent.parent / "Resources" / "application.ini"
    return bundled if bundled.is_file() else binary.parent / "application.ini"


def restart_notice(cfg: Config, running) -> str:
    """One line saying that a Zen running as build `running` was updated while running, or ''."""
    found = updated_while_running(running, installed_ini(cfg))
    if not found:
        return ""
    return (f"Zen was updated while it was running (running {found[0]}, installed {found[1]}) and needs a "
            "restart: until then pages may fail to load")


def _same(a, b) -> bool:
    return a is not None and Path(a).resolve() == Path(b).resolve()


def zen_command(cfg: Config, profile: Path, debugger_socket: Path = None) -> tuple:
    """(argv, extra environment) that start Zen on `profile` with remote control on: flags mode,
    or with `debugger_socket` runtime mode's DevTools socket (ADR-0005). Headless is set here."""
    if debugger_socket:
        cmd, env = [cfg.zen_path, "--profile", str(profile), "--start-debugger-server", str(debugger_socket)], {}
    else:
        # --marionette lets the daemon own its session through a connection whose loss ends it.
        cmd = [cfg.zen_path, "--profile", str(profile), "--remote-debugging-port", str(cfg.port), "--marionette"]
        env = {MARIONETTE_PREFS_ENV: json.dumps({"marionette.port": cfg.marionette_port})}
    if cfg.headless:
        # --headless alone still shows a Dock icon for the first moment; the env var never does.
        cmd, env = cmd + ["--headless"], {**env, "MOZ_HEADLESS": "1"}
    return cmd, env


def shell_line(cfg: Config, profile: Path) -> str:
    """The flags-mode start as a line to paste into a shell (what doctor and errors print)."""
    cmd, env = zen_command(cfg, profile)
    return " ".join([*(f"{k}={shlex.quote(v)}" for k, v in env.items()), shlex.join(cmd)])


def start_zen(cfg: Config, profile: Path, debugger_socket: Path = None) -> subprocess.Popen:
    """Start Zen detached, its output appended to the zen log. Beside a Zen already running from
    the same app, the new one skips update processing so it can't break that Zen (SKIP_UPDATE_ENV)."""
    cmd, env = zen_command(cfg, profile, debugger_socket)
    if zen_pids(cfg):
        env = {**env, SKIP_UPDATE_ENV: "1"}
    log = runfiles.log(cfg, "zen")
    proc = subprocess.Popen(cmd, env={**os.environ, **env}, stdin=subprocess.DEVNULL, stdout=log.open("ab"),
                            stderr=subprocess.STDOUT, start_new_session=True)
    proc.log, proc.log_start = log, log.stat().st_size
    return proc


def failed_start(proc) -> str:
    """If Zen exited with an error, why (the end of what it logged); else ''. Exit 0 can mean it
    handed over to a copy already running, so only an error counts."""
    code = proc.poll()
    if not code:
        return ""
    with proc.log.open("rb") as f:
        f.seek(proc.log_start)
        tail = f.read().decode(errors="replace").strip().splitlines()[-5:]
    return f"Zen exited with code {code}" + (":\n  " + "\n  ".join(tail) if tail else f"; see {proc.log}")


def ensure_automation_prefs(cfg: Config, profile: Path):
    """With automation_prefs=skip, stop Firefox's automation prefs from touching this profile."""
    if cfg.automation_prefs != "skip":
        return
    user_js = profile / "user.js"
    text = user_js.read_text() if user_js.exists() else ""
    if PREF_LINE not in text:
        user_js.write_text(text + ("" if text.endswith("\n") or not text else "\n")
                           + "// Added by zen-harness: keep everyday prefs when remote control is on.\n"
                           + PREF_LINE + "\n")


def launch(cfg: Config, profile: Path, timeout=30.0) -> str:
    ensure_automation_prefs(cfg, profile)
    proc = start_zen(cfg, profile)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if why := failed_start(proc):
            raise ConnectError(why)
        if listener(cfg.port) == "bidi":
            # Marionette starts alongside BiDi; give it a moment so the daemon can use it.
            until = min(deadline, time.time() + 5)
            while marionette_port(cfg) is None and time.time() < until:
                time.sleep(0.25)
            return session_url(cfg)
        time.sleep(0.25)
    raise ConnectError(f"started Zen but it did not open port {cfg.port} within {timeout:.0f}s; see {proc.log}")


def quit_zen(cfg: Config, pid: int, timeout=20.0):
    """Quit gracefully so session restore brings the tabs back."""
    if len(running_zen(cfg)) == 1:
        subprocess.run(["osascript", "-e", f'tell application id "{BUNDLE_ID}" to quit'],
                       capture_output=True, timeout=timeout)
    else:
        subprocess.run(["kill", "-TERM", str(pid)])
    deadline = time.time() + timeout
    while time.time() < deadline:
        if subprocess.run(["kill", "-0", str(pid)], capture_output=True).returncode:
            return
        time.sleep(0.25)
    raise ConnectError("Zen did not quit within "
                       f"{timeout:.0f}s (a 'close tabs?' dialog may be open); quit it, then retry")


def relaunch(cfg: Config) -> str:
    profile = resolve_profile(cfg)
    for pid, prof in running_zen(cfg):
        if _same(prof, profile):
            quit_zen(cfg, pid)
    return launch(cfg, profile)


def start_runtime(cfg: Config, profile: Path, running: bool, timeout=10.0) -> str:
    """remote_mode=runtime: turn remote control on inside Zen without the automation flag.
    No restart: a running Zen is asked through the switch an earlier start left in it, or the
    first time over a short-lived DevTools socket."""
    from . import runtime

    if cfg.port != runtime.RUNTIME_PORT:
        raise ConnectError(f"remote_mode = \"runtime\" always listens on port {runtime.RUNTIME_PORT} "
                           "(Firefox fixes it); set port = 9222 or use remote_mode = \"flags\"")
    missing = runtime.missing_prefs(profile)
    if missing:
        raise ConnectError(runtime.prefs_help(missing))
    if not running and cfg.if_not_running != "launch":
        raise ConnectError("Zen is not running. Open Zen normally, then retry.")
    switch = runfiles.remote_switch(cfg)
    try:
        if not (running and runtime.turn_on(switch)):
            sock = runtime.devtools_socket()
            if running:
                runtime.request_debugger(cfg, profile, sock)
            else:
                sock.unlink(missing_ok=True)
                proc = start_zen(cfg, profile, debugger_socket=sock)
                runtime.wait_for_socket(sock, 30.0, failed=lambda: failed_start(proc))
            runtime.start(sock, switch)
    except (runtime.BootstrapError, OSError, subprocess.SubprocessError) as e:
        raise ConnectError(f"could not turn on remote control inside Zen: {e}") from e
    deadline = time.time() + timeout
    while time.time() < deadline:
        if listener(cfg.port) == "bidi":
            return session_url(cfg)
        time.sleep(0.2)
    raise ConnectError(f"remote control started but port {cfg.port} did not open within {timeout:.0f}s")


def stop_runtime(cfg: Config) -> str:
    """remote_mode=runtime: turn remote control back off inside Zen, through the switch
    start_runtime left there. Returns runtime.stop's answer."""
    from . import runtime

    try:
        return runtime.stop(runfiles.remote_switch(cfg))
    except (runtime.BootstrapError, OSError) as e:
        raise ConnectError(f"could not turn off remote control inside Zen: {e}") from e


def connect(cfg: Config) -> str:
    kind = listener(cfg.port)
    if kind == "bidi":
        return session_url(cfg)
    if kind == "cdp":
        raise ConnectError(f"port {cfg.port} is held by a Chromium browser's DevTools, not Zen. "
                           "Free it or set ZH_PORT to another port.")
    profile = resolve_profile(cfg)
    running = any(_same(prof, profile) for _, prof in running_zen(cfg))
    if cfg.remote_mode == "runtime":
        return start_runtime(cfg, profile, running)
    if running:
        if cfg.if_not_listening == "relaunch":
            return relaunch(cfg)
        raise ConnectError(
            f"Zen is running profile '{profile.name}' without remote control, so the harness can't attach.\n"
            "Fix it one of these ways:\n"
            "  - run `zen-harness relaunch` (quits Zen and reopens it with remote control on;\n"
            "    tabs come back through session restore)\n"
            "  - set if_not_listening = \"relaunch\" in ~/.config/zen-harness/config.toml\n"
            "  - quit Zen and start it yourself with:\n"
            f"    {shell_line(cfg, profile)}")
    if cfg.if_not_running == "launch":
        return launch(cfg, profile)
    raise ConnectError("Zen is not running with remote control. Start it with:\n"
                       f"  {shell_line(cfg, profile)}")
