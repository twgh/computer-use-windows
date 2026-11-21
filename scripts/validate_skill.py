#!/usr/bin/env python3
"""Validate this skill directory.

Why this exists next to the generic skill-creator validator: that one reads
SKILL.md with the platform default encoding, which is GBK on a Chinese Windows
install, so it dies with UnicodeDecodeError on any non-ASCII description. Every
file here is read as UTF-8 explicitly, and the checks are the ones this skill
actually depends on.

Checks (all failures are reported, not just the first):
  * SKILL.md exists and is valid UTF-8.
  * YAML frontmatter is present and closed with `---`.
  * `name`: present, hyphen-case, equal to the directory name.
  * `description`: present, non-empty, no angle brackets.
  * Every `references/…`, `scripts/…` or `assets/…` path mentioned in SKILL.md
    resolves to a real file.
  * SKILL.md and every references/*.md file name no repository-only file
    (README.md, ARCHITECTURE.md, AGENTS.md, LICENSE): those files are excluded
    from the distribution zip, so a pointer at them is a dead link on the
    installed skill. Distributed docs must be self-contained or point at each
    other only.

Usage:
    python validate_skill.py <skill-directory>

Exit codes: 0 valid, 1 invalid, 2 bad invocation.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

NAME_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
BUNDLED_PATH_PATTERN = re.compile(
    r"\b(?:references|scripts|assets)/[A-Za-z0-9_.-]+\.[A-Za-z0-9]+"
)
REQUIRED_FIELDS = ("name", "description")

# Files that stay in the repository and never reach the distribution zip
# (package_skill.py's exclusions). Mentioning them in a distributed document
# reads fine in the repo and breaks on the installed skill.
REPO_ONLY_FILES = ("README.md", "ARCHITECTURE.md", "AGENTS.md", "LICENSE")
REPO_ONLY_PATTERN = re.compile(
    r"\b(?:" + "|".join(re.escape(name) for name in REPO_ONLY_FILES) + r")\b"
)


def read_frontmatter(skill_md: Path) -> tuple[dict[str, str], list[str]]:
    """Return (top-level scalar fields, errors).

    Deliberately not a YAML parser: only flat `key: value` lines are read, which
    covers every field this skill uses and keeps the script dependency-free.
    Nested blocks and list items are skipped by indentation.
    """
    lines = skill_md.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, ["SKILL.md must start with a YAML frontmatter block ('---' on line 1)"]

    end = None
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            end = index
            break
    if end is None:
        return {}, ["SKILL.md frontmatter is not closed with '---'"]

    fields: dict[str, str] = {}
    for line in lines[1:end]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[:1].isspace():
            continue
        key, separator, value = line.partition(":")
        if not separator:
            continue
        fields[key.strip()] = value.strip().strip('"').strip("'")
    return fields, []


def validate_skill(skill_dir: Path) -> list[str]:
    errors: list[str] = []

    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return [f"missing required file: {skill_md}"]

    try:
        fields, frontmatter_errors = read_frontmatter(skill_md)
    except UnicodeDecodeError as exc:
        return [f"SKILL.md is not valid UTF-8 (ASCII-only skills only?): {exc}"]
    errors.extend(frontmatter_errors)

    for field in REQUIRED_FIELDS:
        if not fields.get(field):
            errors.append(f"frontmatter is missing a non-empty `{field}`")

    name = fields.get("name", "")
    if name and not NAME_PATTERN.match(name):
        errors.append(
            f"`name`: {name!r} is not hyphen-case "
            "(lowercase letters, digits and single hyphens only)"
        )
    elif name and name != skill_dir.name:
        errors.append(
            f"`name`: {name!r} does not match the directory name {skill_dir.name!r}"
        )

    description = fields.get("description", "")
    if "<" in description or ">" in description:
        errors.append("`description` must not contain angle brackets")

    # Everything SKILL.md tells an agent to open must actually ship.
    text = skill_md.read_text(encoding="utf-8")
    missing = sorted(
        {
            reference
            for reference in BUNDLED_PATH_PATTERN.findall(text)
            if not (skill_dir / reference).exists()
        }
    )
    for reference in missing:
        errors.append(f"SKILL.md references {reference!r} but no such file exists")

    # Distributed documents must be self-contained. SKILL.md and references/
    # are the only prose that ships; a pointer from them at a repository-only
    # file (README.md, ARCHITECTURE.md, AGENTS.md, LICENSE) is a dead link on
    # the installed skill — caught here in 0.9.0 after exactly that slipped
    # into two references files.
    distributed_docs = [skill_md, *sorted((skill_dir / "references").glob("*.md"))]
    for doc in distributed_docs:
        if not doc.is_file():
            continue
        for match in sorted(set(REPO_ONLY_PATTERN.findall(doc.read_text(encoding="utf-8")))):
            errors.append(
                f"distributed file {doc.relative_to(skill_dir)} mentions "
                f"{match!r}, which never ships in the zip — reword it to be "
                "self-contained or reference a distributed file"
            )

    return errors


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__.strip(), file=sys.stderr)
        return 2

    skill_dir = Path(sys.argv[1]).resolve()
    if not skill_dir.is_dir():
        print(f"error: not a directory: {skill_dir}", file=sys.stderr)
        return 2

    errors = validate_skill(skill_dir)
    if errors:
        print(f"INVALID: {skill_dir}")
        for error in errors:
            print(f"  - {error}")
        return 1

    print(f"Skill is valid: {skill_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
