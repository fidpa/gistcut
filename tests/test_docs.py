"""The CLI reference in README.md quotes the argparse help word for word.

The help is rendered at 80 columns without color, the way the README shows
it. A change to an option has to be copied into the README, or this test
fails.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills" / "gistcut" / "scripts" / "gistcut.py"


@pytest.mark.parametrize("command", ["inspect", "transcript", "transcribe", "cut", "frame", "short"])
def test_readme_quotes_help(command):
    env = {**os.environ, "COLUMNS": "80", "NO_COLOR": "1"}
    env.pop("FORCE_COLOR", None)
    done = subprocess.run(
        [sys.executable, str(SCRIPT), command, "--help"],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert done.stdout.strip() in readme


def test_skill_names_every_subcommand():
    skill = (ROOT / "skills" / "gistcut" / "SKILL.md").read_text(encoding="utf-8")
    for command in ("inspect", "transcript", "transcribe", "cut", "frame", "short"):
        assert f'gistcut.py" {command} ' in skill
