"""Read-only preflight for Git projects sharing an RI deployment."""
import argparse
import ast
import json
import subprocess
from pathlib import Path


def git(root, *args, data=None):
    result = subprocess.run(["git", "-C", str(root), *args], input=data,
                            stdout=subprocess.PIPE, timeout=30)
    if args[0] != "check-ignore" or result.returncode != 1:
        result.check_returncode()
    return result.stdout.decode("utf-8")


def read(root, name):
    path = root / name
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"missing or redirected file: {name}")
    return path.read_bytes().decode("utf-8")


def audit(root):
    root = root.resolve(strict=True)
    owner = Path(git(root, "rev-parse", "--show-toplevel").strip()).resolve()
    prefix = root.relative_to(owner)
    errors = []
    cfg = json.loads(read(owner, ".ewk.json"))
    if not isinstance(cfg, dict):
        raise ValueError("invalid .ewk.json")
    cap = cfg.get("max_instruction_bytes")
    if type(cap) is not int or not 0 < cap <= 256:
        errors.append("expected instruction budget in 1..256 bytes")
    protected = cfg.get("protected_paths")
    if not isinstance(protected, list) or not all(p in protected for p in ("work/", ".ri/")):
        errors.append("protect work/ and .ri/")
    inventory = git(owner, "ls-files", "-co", "--exclude-standard", "-z", "--",
                    ".", ":!.ri", ":!work").split("\0")
    names = {"agents.md", "agents.override.md", "claude.md", "gemini.md", "skill.md",
             ".cursorrules", "copilot-instructions.md"}
    found = {p for p in inventory if Path(p).name.casefold() in names
             or p.startswith((".cursor/rules/", ".github/instructions/"))}
    listed = cfg.get("instruction_files")
    if (cfg.get("strict_instruction_inventory") is not True or "AGENTS.md" not in found
            or not isinstance(listed, list) or not all(isinstance(p, str) for p in listed)
            or sorted(listed) != sorted(found)):
        errors.append("strict instruction inventory mismatch")
    elif type(cap) is int and sum(len(read(owner, p).encode()) for p in found) > min(cap, 256):
        errors.append("combined instruction bytes exceed budget")

    for options in [("README.md",), ("docs/PROTOCOL.md", "docs/02-frozen-problem-statement.md")]:
        if not any((root / p).is_file() and read(root, p).strip() for p in options):
            errors.append(f"missing or empty {options[0]}")
    probes = ("work/probe", ".ri/probe", "results.tsv", "nested/results.tsv")
    paths = [(prefix / p).as_posix() for p in probes]
    matches = git(owner, "check-ignore", "--no-index", "-v", "-n", "-z", "--stdin",
                  data=("\0".join(paths) + "\0").encode()).split("\0")
    for index, path in enumerate(paths):
        source, _, pattern, matched = matches[4 * index:4 * index + 4]
        if (matched != path or Path(source).is_absolute() or Path(source).name != ".gitignore"
                or not pattern or pattern.startswith("!")):
            errors.append(f"missing repository ignore for {path}")
    if git(root, "ls-files", "-co", "--exclude-standard", "-z", "results.tsv", "*/results.tsv"):
        errors.append("tracked or unignored results.tsv")
    # Ignored Python modules can still be imported by a local run.
    for name in git(root, "ls-files", "-co", "-z", "--", "src", ":!src/**/work/**",
                    ":!src/**/.ri/**").split("\0"):
        if name.endswith(".py"):
            tree = ast.parse(read(root, name), filename=name)
            errors.extend(f"{name}:{node.lineno}: runtime assert disappears under -O"
                          for node in ast.walk(tree) if isinstance(node, ast.Assert))
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("projects", nargs="+", type=Path)
    failed = False
    for root in parser.parse_args().projects:
        try:
            errors = audit(root)
        except (ValueError, OSError, SyntaxError, subprocess.SubprocessError) as exc:
            errors = [str(exc)]
        print(json.dumps({"project": root.name, "findings": errors}))
        failed |= bool(errors)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
