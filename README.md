# zen-harness: let AI agents use your Zen browser

**Give Claude Code, Codex or any coding agent hands in the [Zen browser](https://zen-browser.app) you already use: open tabs, click, type, fill forms and read pages, while you stay signed in to everything.**

No separate test browser, no re-logging in, no API keys for each site. The agent runs short Python snippets against your real Zen (Firefox-based), in background tabs, and leaves your own tabs alone. It is fast (~40 ms per call) and cheap on tokens: a whole GitHub page comes back as about 100 lines.

If you know [browser-harness](https://github.com/browser-use/browser-harness): this is **browser-harness for Zen**. Same working style and helper names, rebuilt from scratch on WebDriver BiDi, because Firefox-based browsers don't speak Chrome's DevTools Protocol.

```bash
zen-harness <<'PY'
new_tab("https://github.com/VibiumDev/vibium")
wait_for_load()
print(snapshot("star"))      # @e1 button "Star VibiumDev/vibium"
click("@e1")                 # starred, with your own GitHub login
PY
```

## What you can use it for

- "Search Expedia for flights from Toronto to Tokyo next month and list the three cheapest."
- "Star the repos in this list on GitHub."
- "Open my dashboard and tell me which jobs failed overnight."
- Testing your own web app in the browser where you're already logged in.

## Install

**Easiest: let your agent do it.** Paste this into Claude Code, Codex or any coding agent:

```text
Set up zen-harness for me: follow https://raw.githubusercontent.com/Astatine-213-Tian/zen-harness/main/install.md
```

The agent checks your machine, installs the CLI and its skill, asks you two preferences (which Zen profile, and whether it may restart Zen on its own), saves them to its instructions, and runs a read-only test. The steps are in [install.md](install.md) if you want to read them first.

**By hand.** Requires macOS, [Zen](https://zen-browser.app), Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
uv tool install zen-harness
mkdir -p ~/.claude/skills/zen-harness && zen-harness skill > ~/.claude/skills/zen-harness/SKILL.md
zen-harness doctor
```

Then ask your agent for a browser task. The first call connects to Zen (see [How it connects](#how-it-connects)).

**Update.** `zen-harness update` upgrades the CLI and refreshes the installed skill, so one command brings a machine up to date.

## How it connects

The daemon attaches to whatever Zen is listening for WebDriver BiDi on `port`, whichever profile that is. If nothing is listening:

| Situation | Setting | Options |
|---|---|---|
| Zen is not running | `if_not_running` | `launch` (default): start Zen with remote control on. `instruct`: print the command. |
| Zen is running without remote control | `if_not_listening` | `instruct` (default): print how to fix it. `relaunch`: quit Zen gracefully and reopen it with remote control on. |

The harness never decides these for you; set them to your preference. `zen-harness relaunch` does the restart on demand. Tabs come back through Zen's session restore, so keep "Open previous windows and tabs" on if you rely on that.

To start Zen yourself with remote control on, run `zen-harness doctor`: it prints the exact command for your profile. That command includes `--marionette`, which lets the harness clean up its session even if it is force-killed. A Zen started with only `--remote-debugging-port` works too, without that protection.

## Configuration

Precedence: `ZH_*` env vars > `~/.config/zen-harness/config.toml` > defaults.

```toml
# ~/.config/zen-harness/config.toml
port = 9222
remote_mode = "flags"         # or "runtime": no restart, websites can't tell (opt-in, see below)
profile = ""                  # name from profiles.ini, a directory, or "" for Zen's default
if_not_running = "launch"     # or "instruct"
if_not_listening = "instruct" # or "relaunch"
automation_prefs = "skip"     # or "apply"
marionette_port = 0           # Marionette port when the harness starts Zen; 0 = any free port
headless = false
idle_timeout = 1800           # seconds without calls before the session is released; 0 = never
workspace = "~/.zen-harness"
tab_marker = "🤖"             # prefix on the controlled tab's title; "" to disable
foreground = "never"          # or "allow": let agents show a tab or window (in_front, new_window)
```

`profile` and `automation_prefs` only matter when the harness starts Zen.

## Commands

| Command | What it does |
|---|---|
| `zen-harness <<'PY' … PY` | run a snippet |
| `zen-harness doctor` | config, Zen processes and profiles (and whether Zen needs a restart after an update, or was started with updates off), port and session state |
| `zen-harness status` | is a session open, which tab is controlled |
| `zen-harness stop` | end the session (frees Zen for other tools); in runtime mode also turn remote control off in Zen |
| `zen-harness stop --force` | also end a session a crashed client left open, without restarting Zen (ends whoever's session is open; needs Zen's Marionette) |
| `zen-harness relaunch` | quit Zen and reopen it with remote control on |
| `zen-harness skill` | print the agent skill |
| `zen-harness update` | upgrade zen-harness (`uv tool upgrade`) and refresh the skill installed in `~/.claude/skills`, `~/.codex/skills` or `~/.agents/skills` |

## Things to know

- **One session at a time.** Zen accepts a single remote-control client. While zen-harness holds it, other tools (e.g. Mozilla's `firefox-devtools-mcp`) can't connect; `zen-harness stop` or the idle timeout releases it.
- **Sites can tell, unless you opt into runtime mode.** In the default `flags` mode Zen is started with automation flags, so `navigator.webdriver` is `true` for every page until Zen restarts normally, and some bot-protected sites react to it. With `remote_mode = "runtime"` the harness turns remote control on inside your running Zen instead: no restart, `navigator.webdriver` stays `false`, and Firefox applies no automation prefs. It needs three about:config settings once (`remote.experimental.dynamicstart.enabled`, `devtools.chrome.enabled`, `devtools.debugger.remote-enabled`); see [install.md](install.md#optional-hide-automation-from-websites-runtime-mode). Trade-offs:
  - Those settings let a local program open a DevTools connection with full browser control. The harness opens one only for a moment, on a private socket, and closes it.
  - Firefox fixes the port to 9222.
  - You see a robot icon and a red-striped address bar while it's on. `zen-harness stop` turns it off again (the next snippet turns it back on); the idle timeout only ends the session.
  - Zen asks you to allow it, in two prompts: "Incoming connection" the first time after Zen opens, and "Allow remote control?" each time a session starts. Tick "Remember my decision until the browser exits" on the second one to see it once per Zen run too.
  - Firefox plans to move such sessions into a separate container, which would hide your logins from them.
- **Automation prefs.** In that mode Firefox also applies ~120 "recommended" automation prefs (e.g. turns off Safe Browsing) while it runs. With `automation_prefs = "skip"` (default), the harness adds `user_pref("remote.prefs.recommended", false);` to the profile's `user.js` when it launches the profile, so your everyday settings stay.
- **Force-killing the daemon.** When the harness starts Zen it adds `--marionette` and opens the session through Marionette, which Zen ends as soon as the daemon's connection drops, even after `kill -9`. If Zen was started with only `--remote-debugging-port`, the harness falls back to a plain BiDi session, which Zen keeps after its client disappears: the daemon still ends it on errors, idle timeout and SIGTERM/SIGINT/SIGHUP, but after a `kill -9` run `zen-harness relaunch`. `zen-harness doctor` shows which kind is in use.
- **Zen updates.** A Zen that starts applies the update Zen has downloaded, which breaks any other Zen still open from the same app (new pages stay blank until it restarts). So when the harness starts Zen while another Zen is open (a second profile, a headless one), it starts it with update processing off (`MOZ_DISABLE_UPDATE_PROCESSING`). That Zen keeps its build, also across "Restart to update", until you quit it and open it again; `zen-harness doctor` marks it "updates are off". A Zen started alone, as `zen-harness relaunch` normally does, updates as usual.
- **Your tabs stay yours.** Agents act only on tabs they open (`new_tab`) or pick on purpose (`switch_tab`, or `ensure_real_tab()` for the page you're looking at); with none, helpers raise instead of taking your tab. Each controlled tab carries 🤖 on every page it loads, removed when the session ends.
- **Several agents at once.** Snippets started together share one daemon. Agents that run in parallel set `ZH_AGENT=<name>` to get a controlled tab each.
- **Background tabs, nothing in front.** Agents work in background tabs and never switch your tab or bring Zen forward. Clicks, typing and JS work there; wheel scrolling falls back to scrolling the element under the point. Zen throttles hidden tabs, so lazy loading or infinite feeds can stall; agents first get the data another way. The helpers that show the page (`in_front()`, `new_window()`) stay off unless you set `foreground = "allow"`.
- **Remote Control toggle.** Firefox is adding a built-in "Remote control for AI assistants" toolbar switch that turns this on without restarting (and without `navigator.webdriver`). Zen 1.23.4b ships its backend but not the button yet. zen-harness attaches to it unchanged once it appears.

## zen-harness vs browser-harness

| | browser-harness | zen-harness |
|---|---|---|
| Browser | Chrome, Chromium-based | Zen (Firefox-based) |
| Protocol | Chrome DevTools Protocol | WebDriver BiDi |
| How agents use it | Python snippets, helpers pre-imported | Same, with the same helper names |
| Finding elements | Accessibility tree | `snapshot()`: compact list of controls with `@e3` refs |
| Per call (warm) | ~100–130 ms | ~40 ms |
| Cloud browsers, recordings | Yes | No (local only, by design) |

## FAQ

**Can browser-harness, agent-browser, Playwright MCP or Chrome DevTools MCP control Zen?** Not your running Zen. browser-harness, agent-browser and Chrome DevTools MCP need Chrome's DevTools Protocol, which Firefox removed; Playwright drives its own bundled Firefox build, not your browser and logins. Mozilla's `firefox-devtools-mcp` can attach to Firefox, but as an MCP server (tool definitions every turn, page snapshots in context). zen-harness keeps the low-token "agent writes a short script" style.

**Does it work with regular Firefox?** No. zen-harness is built and tested only for Zen, and Firefox isn't supported.

**Is it safe to point at my real browser?** The agent can do anything you can do in that browser, so use it with agents and tasks you trust. It works in tabs it opens, marks the tab it controls with 🤖, and the bundled skill tells agents to stop at passwords, payments and MFA.

**Windows or Linux?** Not yet; process and profile handling is macOS-only today.

## Develop

```bash
uv sync
uv run pytest        # runs snippets against a headless Zen on a throwaway profile
```

Design decisions: [docs/adr/](docs/adr/). Open work: [GitHub issues](https://github.com/Astatine-213-Tian/zen-harness/issues). Agent conventions: [AGENTS.md](AGENTS.md).
