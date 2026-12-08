"""Enforce the reviewed root instruction set on tracked and candidate files."""
import json
import subprocess
from pathlib import Path


def main() -> None:
    config = json.loads(Path(".ewk.json").read_bytes())
    tracked = subprocess.check_output(["git", "ls-files", "--cached", "--others",
                                       "--exclude-standard", "-z"], timeout=20)
    discovered = set()
    for file in tracked.decode().split("\0"):
        path = Path(file)
        if not file or not path.is_file():
            continue
        parent_names = {name.casefold() for name in path.parts[:-1]}
        if (path.name.casefold() in {"agents.md", "agents.override.md", "skill.md", "claude.md",
                                    "gemini.md", ".cursorrules", "copilot-instructions.md"}
                or "instructions" in parent_names and ".github" in parent_names
                or ".cursor" in parent_names and "rules" in parent_names):
            discovered.add(path.as_posix())
    if discovered != set(config["instruction_files"]):
        raise SystemExit(f"Agent instruction inventory differs from the reviewed set: {sorted(discovered)}")
    total = sum(len(Path(name).read_bytes().replace(b"\r\n", b"\n")) for name in discovered)
    if total > config["max_instruction_bytes"]:
        raise SystemExit(f"Agent instruction budget exceeded: {total} bytes")
    print(f"Reviewed instruction paths and byte budget: {total} bytes")


if __name__ == "__main__":
    main()
