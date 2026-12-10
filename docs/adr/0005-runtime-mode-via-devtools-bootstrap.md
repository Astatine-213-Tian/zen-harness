---
status: accepted
---

# Opt-in runtime mode starts remote control through a short-lived DevTools socket

In flags mode, Firefox treats the browser as under automation: `navigator.webdriver` is true on every page, and some bot-protected sites react to that. No pref turns this off. Firefox's runtime start, `RemoteAgent.startAtRuntime({isBrowserAutomation: false})`, avoids both the flag and the automation prefs, but Zen 1.23 ships no button or other way to call it.

So with `remote_mode = "runtime"` the harness:
1. forwards `--start-debugger-server <0700 Unix socket>` to the running Zen, or starts Zen with that flag;
2. evaluates the runtime start for the Remote Agent and for Marionette (with its port temporarily set to 0) over Firefox's DevTools protocol (RDP);
3. closes the DevTools listeners and deletes the socket.

It is opt-in because it needs three about:config settings that let a local program open a DevTools connection with full control of the browser. The harness never sets them itself.

`zen-harness stop` turns it off again, and the next snippet turns it back on, both without another DevTools connection (Zen asks the user to allow every one). While starting, step 2 also leaves a switch in Zen: a Unix socket in the harness's private folder that takes one word. "off" calls `stopAtRuntime()` on Marionette and the Remote Agent; "on" runs the same runtime start as step 2. The switch stays until Zen quits. "off" answers "busy" and does nothing while a session is open, since stopping the Remote Agent would end another tool's session, and it only turns off a remote control that the switch turned on. The switch exists only where the harness turned remote control on, so a Zen started with automation flags, or by Zen's own button, is left alone. The harness checks the three settings before every turn-on, through the switch or not. The idle timeout and signals only end the session.

## Consequences

- Firefox hard-codes the runtime port to 9222 and quits the whole browser if that port is busy, so the harness refuses runtime mode on any other port.
- The user sees a robot icon and a red-striped address bar until `zen-harness stop`.
- Zen asks the user twice. DevTools shows its "Incoming connection" prompt once per Zen run, since only the first turn-on goes through DevTools. The Remote Agent shows "Allow remote control?" for every new session, unless the user ticks its "Remember my decision until the browser exits" box.
- While Zen runs, any program running as the user can turn remote control on through the switch, without the DevTools prompt. Opening a session still needs "Allow remote control?", unless the user had Zen remember the answer.
- Firefox plans to confine these sessions to a separate container (Bug 2072964). If that ships, runtime sessions lose the user's logins, and this decision needs revisiting. Switch to Zen's own Remote Control button once it ships.
