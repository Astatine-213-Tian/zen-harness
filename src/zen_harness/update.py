"""`zen-harness update`: upgrade the installed CLI, then refresh the installed copies of the skill."""
import shutil
import subprocess
import sys
from pathlib import Path

from . import ipc

# Folders agents load skills from, under the home folder. Only a copy that is already
# there is refreshed; install.md says how to install one.
SKILL_HOMES = (".claude/skills", ".codex/skills", ".agents/skills")
INSTALL_SKILL = "mkdir -p ~/.claude/skills/zen-harness && zen-harness skill > ~/.claude/skills/zen-harness/SKILL.md"


def update(cfg) -> int:
    uv = shutil.which("uv")
    if not uv:
        print("zen-harness: `update` needs uv (https://docs.astral.sh/uv/). Without it, upgrade with the "
              "tool that installed zen-harness, then save `zen-harness skill` over your agent's copy.",
              file=sys.stderr)
        return 1
    # uv upgrades from where the tool was installed (PyPI, or the git repository) and says what changed.
    code = subprocess.run([uv, "tool", "upgrade", "zen-harness"]).returncode
    if code:
        return code
    # This process still runs the code from before the upgrade, so a new one prints the skill.
    skill = subprocess.run([sys.executable, "-m", "zen_harness.run", "skill"],
                           capture_output=True, text=True, check=True).stdout
    copies = [p for p in (Path.home() / home / "zen-harness/SKILL.md" for home in SKILL_HOMES) if p.is_file()]
    for path in copies:
        if path.read_text() == skill:
            print(f"skill is current: {path}")
        else:
            path.write_text(skill)
            print(f"skill refreshed: {path}")
    if not copies:
        print(f"no installed skill found; install it with:\n  {INSTALL_SKILL}")
    if ipc.daemon_alive(cfg):
        print("A session is open and keeps running the version it started with; `zen-harness stop` ends it.")
    return 0
