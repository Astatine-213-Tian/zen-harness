# zen-harness

A CLI that lets coding agents drive the user's real Zen browser over WebDriver BiDi. User-facing docs: `README.md`; agent setup: `install.md`; the skill agents load: `src/zen_harness/SKILL.md`.

## Develop

```bash
uv sync
uv run pytest -q          # runs snippets against a headless Zen on a throwaway profile
ZH_TEST_PORT=9361 uv run pytest -q   # pick another port to run suites side by side
uv run pytest -q tests/test_settle.py   # page settle module, in-process, no Zen needed
```

Tests and experiments must never touch the user's running Zen: use throwaway profiles and ports other than 9222.

A Zen that starts applies any update Zen has staged, replacing the app's files under every Zen still running from that app; the user's Zen then loads no new page until it restarts. `MOZ_DISABLE_UPDATE_PROCESSING=1` in the starting Zen's environment makes it leave the update alone. `tests/conftest.py` sets it for every process the suite starts, and the harness adds it whenever it starts Zen beside a running one. Set it yourself for any Zen you start another way (a script, a one-off experiment). Evidence and trade-offs: `docs/adr/0011-starts-beside-a-running-zen-skip-updates.md`.

## Release

The version is `__version__` in `src/zen_harness/__init__.py`. To release, bump it, commit, then push a tag of the same number:

```bash
git tag v0.2.0 && git push origin main v0.2.0
```

`.github/workflows/release.yml` publishes the tag to PyPI and makes the GitHub release; it fails if the tag and `__version__` differ. Each machine then gets the release with `zen-harness update`.

## Agent skills

### Issue tracker

Issues live in GitHub Issues for `Astatine-213-Tian/zen-harness`, via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

The five default labels: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.
