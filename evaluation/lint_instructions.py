"""Enforce the reviewed root instruction set and pruned README budget on tracked and candidate files."""
import ast
import json
import subprocess
from pathlib import Path

MAX_README_BYTES = 2400


def _package_version() -> str:
    tree = ast.parse(Path("ri/__init__.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__version__" for t in node.targets):
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                return node.value.value
    raise SystemExit("Unable to locate __version__ in ri/__init__.py")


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
    readme_bytes = Path("README.md").read_bytes().replace(b"\r\n", b"\n")
    if len(readme_bytes) > MAX_README_BYTES:
        raise SystemExit(f"README.md exceeds pruned budget ({len(readme_bytes)} > {MAX_README_BYTES} bytes)")
    version = _package_version()
    if version not in readme_bytes.decode("utf-8"):
        raise SystemExit(f"README.md does not reference ri.__version__ {version}")
    print(f"Reviewed instruction paths and byte budget: {total} bytes; README: {len(readme_bytes)} bytes ({version})")


if __name__ == "__main__":
    main()
