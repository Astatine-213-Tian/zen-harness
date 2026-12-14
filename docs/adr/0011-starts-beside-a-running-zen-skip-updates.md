# A Zen started beside a running Zen skips update processing

Firefox applies a staged update when a browser process starts (`ProcessUpdates`, called from `toolkit/xre/nsAppRunner.cpp`). Its check for another running instance covers only background tasks, so a second Zen on another profile swaps the new build into the app while the first Zen still runs from it. The first Zen can then start no new content process: new pages stay blank until it restarts. On 2026-12-11 an update was swapped in under the user's running Zen four seconds after a test run started. A cloned Zen.app with a staged update reproduces it: a plain second start, a harness launch, and a second start on the profile of a running headless Zen each made the updater log "Performing a replace request" under the Zen that was running.

So every Zen the harness starts while another Zen runs from the same app gets `MOZ_DISABLE_UPDATE_PROCESSING=1` (Gecko 154 and later, Mozilla bug 2055849), and so does the short-lived Zen that forwards `--start-debugger-server` to a running one. The test suite sets it for every process it starts, whether or not another Zen runs. With it set, the same starts on the clone left the staged update in place. A Zen started alone gets no switch and updates as usual, which is what `zen-harness relaunch` normally does. Running tests from a copy of the app was the alternative; the switch is one environment variable and also covers the harness's own launches.

Consequences:

- The switch stays in that Zen's environment across its own restarts (seen on the clone), so "Restart to update" there keeps the old build. The update is applied the next time Zen is quit and opened again with no switch. That is the price of not breaking the other Zen. Zen itself gives no sign of it, so `zen-harness doctor` marks each running Zen that has the switch in its environment.
- A Zen older than Gecko 154 ignores the switch. Zen 1.24.3b is Firefox 160, which has it.
- The harness can't stop Zen itself: opening Zen from the Dock beside a Zen the harness started applies a staged update under that one.
