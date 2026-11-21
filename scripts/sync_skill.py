#!/usr/bin/env python3
"""Sync the built skill into the local install directory.

The install directory (default ~/.agents/skills/computer-use-windows) is what
the agent client discovers and what the MCP config points at. Developing in
another checkout means the install drifts: the running server keeps old code
and the loaded SKILL.md describes old behaviour. This script installs exactly
what package_skill.py would zip — same allowlist, same bundle gate — over the
install tree in place, so "installed shape" and "zip shape" can never diverge.

What it does:
  * refuses to sync a missing, stale or non-self-contained bundle — the same
    `validate_bundle_entry` gate as packaging (a stale sync would pin the
    running server to old code just like a stale zip would);
  * copies every allowlisted file over the install tree (`collect_files`, the
    exact list the zip carries);
  * deletes files under the install tree that the allowlist does not carry —
    a zip upgrade only overwrites what it contains, so a file dropped from a
    later version would otherwise survive forever as a stale copy;
  * never touches project/.runtime in the install — the self-bootstrapped
    venv is machine-local state, deliberately absent from the zip;
  * refuses a target that exists, is non-empty, and has no SKILL.md — that is
    not a computer-use-windows install and deletion must not run there.

Usage:
    python scripts/sync_skill.py               # default install directory
    python scripts/sync_skill.py <target>      # another install path
    python scripts/sync_skill.py --dry-run     # list actions, change nothing
"""

from __future__ import annotations

import argparse
import importlib.util
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TARGET = Path.home() / ".agents" / "skills" / "computer-use-windows"

# Machine-local state inside the install tree. The zip never carries it and a
# sync must never delete it: wiping the venv would turn the next tool call
# into a full dependency re-bootstrap.
MACHINE_LOCAL_PREFIX = ("project", ".runtime")


def load_packager():
    spec = importlib.util.spec_from_file_location(
        "package_skill_for_sync", ROOT / "scripts" / "package_skill.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def is_machine_local(rel_posix: str) -> bool:
    parts = rel_posix.split("/")
    return len(parts) >= 2 and parts[:2] == list(MACHINE_LOCAL_PREFIX)


def plan_sync(
    source: Path, target: Path
) -> tuple[list[str], list[tuple[Path, Path]], list[Path]]:
    """Validate source and target, return (errors, copies, stale deletions)."""
    packager = load_packager()

    if not source.is_dir():
        return [f"source is not a directory: {source}"], [], []
    src, dst = source.resolve(), target.resolve()
    if src == dst:
        return ["source and target are the same directory"], [], []
    if dst.is_relative_to(src):
        return [f"target {dst} is inside the source tree {src}"], [], []
    if src.is_relative_to(dst):
        return [f"source {src} is inside the target tree {dst}"], [], []

    bundle_errors = packager.validate_bundle_entry(source)
    if bundle_errors:
        return bundle_errors, [], []

    allowed = {p.relative_to(source) for p in packager.collect_files(source)}
    if not allowed:
        return ["no distributable files found in source"], [], []

    if target.is_dir() and any(target.iterdir()) and not (target / "SKILL.md").is_file():
        return [
            f"target does not look like a computer-use-windows install "
            f"(no SKILL.md): {dst} — refusing to delete anything there"
        ], [], []

    copies = [(source / rel, target / rel) for rel in sorted(allowed)]

    stale: list[Path] = []
    if target.is_dir():
        for path in sorted(target.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(target)
            if rel in allowed or is_machine_local(rel.as_posix()):
                continue
            stale.append(path)
    return [], copies, stale


def prune_empty_dirs(target: Path) -> int:
    """Remove directories left empty by stale deletions, keeping .runtime."""
    removed = 0
    dirs = [d for d in target.rglob("*") if d.is_dir()]
    # Deepest first: children are gone by the time the parent is visited.
    for d in sorted(dirs, key=lambda p: len(p.parts), reverse=True):
        rel = d.relative_to(target).as_posix()
        if is_machine_local(rel) or is_machine_local(rel + "/x"):
            continue
        try:
            next(d.iterdir())
        except StopIteration:
            d.rmdir()
            removed += 1
        except OSError:
            pass
    return removed


def sync(source: Path, target: Path, dry_run: bool = False) -> list[str]:
    """Plan and (unless dry_run) perform the sync. Returns error strings."""
    errors, copies, stale = plan_sync(source, target)
    if errors:
        return errors

    if dry_run:
        for src_file, dst_file in copies:
            print(f"  copy {src_file.relative_to(source)} -> {dst_file}")
        for path in stale:
            print(f"  delete {path.relative_to(target)}")
        print(
            f"dry run: would copy {len(copies)} file(s), delete {len(stale)} stale file(s); "
            "project/.runtime is always preserved"
        )
        return []

    target.mkdir(parents=True, exist_ok=True)
    for src_file, dst_file in copies:
        try:
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dst_file)
            print(f"  copy {src_file.relative_to(source)}")
        except OSError as exc:
            errors.append(f"cannot copy {src_file.relative_to(source)}: {exc}")

    for path in stale:
        try:
            path.unlink()
            print(f"  delete {path.relative_to(target)}")
        except OSError as exc:
            errors.append(f"cannot delete stale {path.relative_to(target)}: {exc}")

    pruned = prune_empty_dirs(target)
    print(
        f"synced {len(copies)} file(s), removed {len(stale)} stale file(s), "
        f"pruned {pruned} empty dir(s); project/.runtime preserved"
    )
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync the skill into a local install directory.")
    parser.add_argument("target", nargs="?", default=str(DEFAULT_TARGET))
    parser.add_argument("--dry-run", action="store_true", help="list actions without changing anything")
    args = parser.parse_args()

    source = ROOT
    target = Path(args.target)
    print(f"sync {source} -> {target}")
    errors = sync(source, target, dry_run=args.dry_run)
    if errors:
        for message in errors:
            print(f"error: {message}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
