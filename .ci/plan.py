#!/usr/bin/env python3
"""Determine which plugins and test shards CI should run."""

import argparse
import json
import os
import subprocess
from dataclasses import dataclass

IGNORED_ROOT_FILES = frozenset(
    {
        "Dockerfile",
        ".gitignore",
        ".gitmodules",
        "LICENSE",
    }
)
IGNORED_ROOT_SUFFIXES = (".md", ".toml", ".yml", ".lock")
IGNORED_PREFIXES = (".github/", ".ci/", "archived/")


@dataclass(frozen=True)
class DiffEntry:
    old_mode: str
    new_mode: str
    status: str
    path: str


def is_ignored(path: str) -> bool:
    if path.startswith(IGNORED_PREFIXES):
        return True
    return "/" not in path and (
        path in IGNORED_ROOT_FILES or path.endswith(IGNORED_ROOT_SUFFIXES)
    )


def git_has_commit(ref: str) -> bool:
    result = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return result.returncode == 0


def resolve_diff_refs(
    base_sha: str | None, base_ref: str | None, head_ref: str
) -> tuple[str, str, bool]:
    """Return (base, head, use_three_dot) for diffing a pull request."""
    if base_ref:
        return base_ref, head_ref, False

    # On GitHub pull_request events, actions/checkout checks out the synthetic
    # merge commit refs/pull/<N>/merge whose first parent is the base branch tip.
    if head_ref == "HEAD" and git_has_commit("HEAD^2"):
        return "HEAD^1", "HEAD", False

    if not base_sha:
        raise RuntimeError(
            "Unable to determine PR diff base: HEAD is not a merge commit and --base-sha was not provided."
        )

    if not git_has_commit(base_sha):
        subprocess.run(
            ["git", "fetch", "--no-tags", "--depth=1", "origin", base_sha],
            check=True,
        )

    merge_base = subprocess.run(
        ["git", "merge-base", base_sha, head_ref],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return base_sha, head_ref, merge_base.returncode == 0


def get_diff_entries(base: str, head: str, three_dot: bool) -> list[DiffEntry]:
    diff_range = [f"{base}...{head}"] if three_dot else [base, head]
    raw = subprocess.check_output(
        [
            "git",
            "diff",
            "--raw",
            "--no-renames",
            "--ignore-submodules=none",
            "-z",
            *diff_range,
        ]
    )
    if not raw:
        return []

    parts = raw.split(b"\0")
    entries: list[DiffEntry] = []
    for i in range(0, len(parts) - 1, 2):
        meta = parts[i].decode("utf-8", errors="surrogateescape")
        path = parts[i + 1].decode("utf-8", errors="surrogateescape")
        fields = meta.lstrip(":").split()
        old_mode, new_mode, _, _, status = fields[:5]
        entries.append(
            DiffEntry(
                old_mode=old_mode,
                new_mode=new_mode,
                status=status,
                path=path,
            )
        )
    return entries


def get_existing_top_dirs(head_ref: str) -> set[str]:
    raw = subprocess.check_output(["git", "ls-tree", "-z", head_ref])
    dirs: set[str] = set()
    for entry in raw.split(b"\0"):
        if not entry:
            continue
        header, _, name = entry.partition(b"\t")
        _, obj_type, _ = header.decode("ascii").split(" ", 2)
        if obj_type in ("tree", "commit"):
            dirs.add(name.decode("utf-8", errors="surrogateescape"))
    return dirs


def plan_changes(
    entries: list[DiffEntry], existing_dirs: set[str], max_shards: int
) -> tuple[bool, list[str], int]:
    plugin_dirs: set[str] = set()
    root_changed = False

    for entry in entries:
        if is_ignored(entry.path):
            print(f"  ignored: {entry.path}")
            continue

        is_submodule = entry.new_mode == "160000" or (
            entry.old_mode == "160000" and entry.new_mode == "000000"
        )
        if is_submodule or "/" in entry.path:
            top_dir = entry.path.split("/", 1)[0]
            if top_dir.startswith("."):
                print(f"  root (dot-dir): {entry.path}")
                root_changed = True
            elif top_dir in existing_dirs:
                kind = "submodule" if is_submodule else "plugin"
                print(f"  {kind} ({top_dir}): {entry.path}")
                plugin_dirs.add(top_dir)
            else:
                print(f"  deleted dir ({top_dir}): {entry.path}")
        else:
            print(f"  root file: {entry.path}")
            root_changed = True

    if root_changed:
        return True, [], max_shards

    if plugin_dirs:
        sorted_dirs = sorted(plugin_dirs)
        group_count = min(len(sorted_dirs), max_shards)
        return True, sorted_dirs, group_count

    return False, [], max_shards


def write_outputs(
    output_path: str | None,
    run_ci: bool,
    plugin_dirs: list[str],
    group_count: int,
) -> None:
    groups = json.dumps(list(range(1, group_count + 1)), separators=(",", ":"))
    outputs = {
        "run_ci": "true" if run_ci else "false",
        "plugin_dirs": " ".join(plugin_dirs),
        "group_count": str(group_count),
        "groups": groups,
    }
    for key, value in outputs.items():
        print(f"{key}={value}")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as f:
            for key, value in outputs.items():
                f.write(f"{key}={value}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Plan CI test shards.")
    parser.add_argument(
        "--event-name",
        default=os.environ.get("GITHUB_EVENT_NAME", "push"),
        help="GitHub Actions event name",
    )
    parser.add_argument(
        "--base-sha",
        default="",
        help="Pull request base commit SHA (fallback if HEAD is not a merge commit)",
    )
    parser.add_argument(
        "--base-ref",
        default="",
        help="Explicit base git ref for diffing (for local testing)",
    )
    parser.add_argument(
        "--head-ref",
        default="HEAD",
        help="Head git ref for diffing (default: HEAD)",
    )
    parser.add_argument(
        "--max-shards",
        type=int,
        default=4,
        help="Maximum number of test shards",
    )
    parser.add_argument(
        "--github-output",
        default=os.environ.get("GITHUB_OUTPUT", ""),
        help="Path to GITHUB_OUTPUT file",
    )
    args = parser.parse_args()

    if args.max_shards < 1:
        parser.error("--max-shards must be >= 1")

    if args.event_name == "pull_request":
        base, head, three_dot = resolve_diff_refs(
            args.base_sha or None, args.base_ref or None, args.head_ref
        )
        sep = "..." if three_dot else ".."
        print(f"Diffing {base}{sep}{head}:")
        entries = get_diff_entries(base, head, three_dot)
        existing_dirs = get_existing_top_dirs(head)
        run_ci, plugin_dirs, group_count = plan_changes(
            entries, existing_dirs, args.max_shards
        )
    else:
        run_ci, plugin_dirs, group_count = True, [], args.max_shards

    write_outputs(args.github_output or None, run_ci, plugin_dirs, group_count)


if __name__ == "__main__":
    main()
