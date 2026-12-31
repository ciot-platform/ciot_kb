#!/usr/bin/env python3
"""Check that links to files of the CIOT repositories name an existing file on a maintained branch or a fixed version."""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable
from urllib.parse import quote, unquote

ROOT = Path(__file__).resolve().parents[1]
LINK = re.compile(r"https://github\.com/(ciot-platform/[\w.-]+)/(?:blob|tree)/([^/\s)#?>`]+)/?([^\s)#?>`]*)")
BRANCHES = {"develop", "main", "release"}
FIXED = re.compile(r"[0-9a-f]{40}|v\d+(?:\.\d+){3}")


def paths_of(repository: str, ref: str) -> set[str] | None:
    """Return every file and folder at a branch, tag, or commit, or None when it does not exist."""
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repository}/git/trees/{quote(ref)}?recursive=1",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "link-check"},
    )
    if token := os.environ.get("GITHUB_TOKEN"):
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise
    if data["truncated"]:
        raise OSError(f"the file list of {repository} is not complete")
    return {"", *(entry["path"] for entry in data["tree"])}


def check(files: list[Path], paths: Callable[[str, str], set[str] | None]) -> tuple[int, list[str]]:
    known: dict[tuple[str, str], set[str] | None] = {}
    errors, count = [], 0
    for file in files:
        for repository, ref, path in LINK.findall(file.read_text(encoding="utf-8")):
            count += 1
            where = f"{file.name}: {repository}/{ref}/{path}"
            if ref not in BRANCHES and not FIXED.fullmatch(ref):
                errors.append(f"{where}: {ref} is not a maintained branch, a commit, or a version")
                continue
            if (repository, ref) not in known:
                known[repository, ref] = paths(repository, ref)
            found = known[repository, ref]
            if found is None:
                errors.append(f"{where}: {ref} does not exist")
            elif unquote(path).strip("/") not in found:
                errors.append(f"{where}: the file does not exist")
    return count, errors


def main() -> int:
    files = [path for path in sorted(ROOT.rglob("*.md")) if not {".venv", ".deps"} & set(path.parts)]
    try:
        count, errors = check(files, paths_of)
    except (OSError, ValueError) as error:
        print(f"The links could not be checked: {error}")
        return 2
    for error in errors:
        print(f"- {error}")
    print(f"{count} links checked, {len(errors)} wrong.")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
