#!/usr/bin/env python3
"""Validate CIOT KB structure and repository policies without external dependencies."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARKDOWN = list(ROOT.rglob("*.md"))
SKILLS_DIR = ROOT / ".github" / "skills"
LINK_PATTERN = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
HARDCODED_PORT = re.compile(r"\bCOM\d+\b|/dev/tty(?:USB|ACM)\d+\b")
CREDENTIAL = re.compile(
    r"(?i)\b\w*(?:password|passwd|passphrase|secret|api[_-]?key|access[_-]?token)\w*[\"'`]?\s*[:=]\s*[\"'`](?![$<{%])[^\"'`\s]{4,}[\"'`]"
)
COPIED_C = re.compile(r"\btypedef\s+struct\b|^\s*message\s+\w+\s*\{", re.MULTILINE)


def skill_errors() -> list[str]:
    errors: list[str] = []
    skills = sorted(SKILLS_DIR.glob("*/SKILL.md")) if SKILLS_DIR.exists() else []
    if not skills:
        return ["No project skills were found under .github/skills."]

    for skill_file in skills:
        text = skill_file.read_text(encoding="utf-8")
        folder = skill_file.parent.name
        match = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
        if not match:
            errors.append(f"{skill_file.relative_to(ROOT)}: missing YAML frontmatter")
            continue
        frontmatter = match.group(1)
        name_match = re.search(r"^name:\s*([^\s]+)\s*$", frontmatter, re.MULTILINE)
        if not name_match or name_match.group(1) != folder:
            errors.append(f"{skill_file.relative_to(ROOT)}: skill name must match folder '{folder}'")
        if not re.search(r"^description:\s*['\"].+['\"]\s*$", frontmatter, re.MULTILINE):
            errors.append(f"{skill_file.relative_to(ROOT)}: description must be non-empty and quoted")
    return errors


def link_errors() -> list[str]:
    errors: list[str] = []
    for markdown_file in MARKDOWN:
        text = markdown_file.read_text(encoding="utf-8")
        for raw_target in LINK_PATTERN.findall(text):
            target = raw_target.split("#", 1)[0]
            if not target or "://" in target or target.startswith("mailto:"):
                continue
            destination = (markdown_file.parent / target).resolve()
            try:
                destination.relative_to(ROOT)
            except ValueError:
                errors.append(f"{markdown_file.relative_to(ROOT)}: link escapes repository: {raw_target}")
                continue
            if not destination.exists():
                errors.append(f"{markdown_file.relative_to(ROOT)}: missing local link: {raw_target}")
    return errors


def policy_errors() -> list[str]:
    errors: list[str] = []
    candidates = list(MARKDOWN)
    for folder in ("templates", "scenarios"):
        candidates += list((ROOT / folder).glob("*.json"))
    for file_path in candidates:
        relative = file_path.relative_to(ROOT).as_posix()
        text = file_path.read_text(encoding="utf-8")
        if port := HARDCODED_PORT.search(text):
            errors.append(f"{relative}: hardcoded serial port '{port.group(0)}'")
        if CREDENTIAL.search(text):
            errors.append(f"{relative}: a credential is written in the text")
        if schema := COPIED_C.search(text):
            errors.append(f"{relative}: copied C/protobuf definition starts with '{schema.group(0).strip()}'")
    return errors


def content_errors() -> list[str]:
    errors: list[str] = []
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    capabilities = (ROOT / "docs" / "capabilities.md").read_text(encoding="utf-8")
    if "written in English" not in readme:
        errors.append("README.md: missing English language policy")
    for target in ("Windows", "Linux/WSL", "ESP32", "nRF52 PCA10040"):
        if target not in capabilities:
            errors.append(f"docs/capabilities.md: missing target '{target}'")
    return errors


def main() -> int:
    errors = [*skill_errors(), *link_errors(), *policy_errors(), *content_errors()]
    if errors:
        print("KB validation failed:")
        for error in errors:
            print(f"- {error}")
        return 1
    print(f"KB validation passed: {len(MARKDOWN)} Markdown files checked.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
