"""Build the distributable Story-Agent skill ZIP from an explicit file list."""

import argparse
from pathlib import Path
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "story-agent"
DEFAULT_OUTPUT = ROOT / "dist" / "story-agent.zip"
MEMBERS = (
    "LICENSE.txt",
    "SKILL.md",
    "references/tools.md",
    "references/troubleshooting.md",
    "references/workflows.md",
    "setup/claude-code.md",
    "setup/codex.md",
    "setup/cursor.md",
    "setup/install.md",
    "setup/templates/claude-code.json",
    "setup/templates/codex.toml",
    "setup/templates/cursor.json",
)


def build(output: Path) -> None:
    entries = {}
    for member in MEMBERS:
        source = SKILL / member
        if source.resolve() != source or not source.is_file():
            raise ValueError(f"Expected a regular file in the skill directory: {member}")
        entries[member] = source.read_text(encoding="utf-8").encode("utf-8")

    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "w") as archive:
        for member, content in entries.items():
            entry = ZipInfo(f"{SKILL.name}/{member}", date_time=(1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, content)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    build(args.output)
    print(args.output)
