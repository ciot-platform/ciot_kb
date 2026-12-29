"""Match the checklist of a GitHub issue with recorded evidence, and report the result.

The text of an issue is data. It is compared and shown, and never decides what runs. Writing to GitHub is
limited to one report comment, ticks in the checklist, and new defect issues.
"""
from __future__ import annotations

import json
import re
import subprocess
from collections import Counter
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import local_state as lab
from ciot_client import Redactor

SCHEMA = 1
FIRMWARE = "ciot-platform/ciot_c"
REPOSITORIES = {FIRMWARE, "ciot-platform/ciot_kb", "ciot-platform/ciot_protos", "ciot-platform/ciot_dart"}
AUTHORS = {"OWNER", "MEMBER", "COLLABORATOR"}
REPORT_MARK = "<!-- ciot-lab-report -->"
PAGE = 100
# One failed run can be bad luck. A defect is filed only when it repeats.
MIN_FAILURES = 2
MAX_TEXT = 240
RANK = ("fail", "blocked", "needs_human", "pass", "not_applicable")

REFERENCE = re.compile(r"([A-Za-z0-9-]+/[A-Za-z0-9_.-]+)#([1-9]\d*)")
CHECKBOX = re.compile(r"(\s*(?:[-*+]|\d+[.)]) \[)([ xX])(\]\s+)(.*\S)\s*")
OPEN_BOX = re.compile(r"^(\s*(?:[-*+]|\d+[.)]) \[) (\])")
HEADING = re.compile(r"#{1,6}\s+(.*?)\s*#*\s*")
FENCE = re.compile(r"\s{0,3}(`{3,}|~{3,})")
NEED = re.compile(r"(scenario|program):([A-Za-z0-9_-]+)@([a-z0-9-]+)|check:(.+)")
WRITES = (
    ("POST", re.compile(r"repos/([^/]+/[^/]+)/issues"), {"title", "body"}),
    ("POST", re.compile(r"repos/([^/]+/[^/]+)/issues/\d+/comments"), {"body"}),
    ("PATCH", re.compile(r"repos/([^/]+/[^/]+)/issues/comments/\d+"), {"body"}),
    ("PATCH", re.compile(r"repos/([^/]+/[^/]+)/issues/\d+"), {"body"}),
)
PRIVATE = (
    (re.compile(r"\b(?:10|192\.168|169\.254|172\.(?:1[6-9]|2\d|3[01]))(?:\.\d{1,3}){2,3}\b"), "<address>"),
    (re.compile(r"\b[0-9A-Fa-f]{2}(?:[:-][0-9A-Fa-f]{2}){5}\b"), "<mac>"),
    (re.compile(r"\bCOM\d+\b|/dev/(?:tty|serial)[^\s'\"]*"), "<port>"),
    (re.compile(r"(?<![A-Za-z])[A-Za-z]:[\\/][^\s'\"]*|(?<![\w.:/])/(?:home|root|tmp|mnt|Users)/[^\s'\"]*"), "<path>"),
)


class IssueError(Exception):
    """The issue cannot be read, used, or changed."""


def gh(method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
    command = ["gh", "api", "--method", method, path]
    if payload is not None:
        command += ["--input", "-"]
    try:
        result = subprocess.run(
            command, input=json.dumps(payload) if payload is not None else "", capture_output=True,
            text=True, encoding="utf-8", errors="replace", check=False, timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise IssueError(f"the GitHub CLI did not answer: {error}") from error
    if result.returncode:
        raise IssueError(f"GitHub refused {method} {path}: {result.stderr.strip()[:200]}")
    return json.loads(result.stdout)


class Github:
    def __init__(self, call: Callable[..., Any] = gh) -> None:
        self._call = call

    def read(self, path: str) -> Any:
        return self._call("GET", path)

    def pages(self, path: str, key: str = "") -> list[Any]:
        found: list[Any] = []
        separator = "&" if "?" in path else "?"
        page = 1
        while True:
            data = self.read(f"{path}{separator}per_page={PAGE}&page={page}")
            entries = data[key] if key else data
            found += entries
            if len(entries) < PAGE:
                return found
            page += 1

    def write(self, method: str, path: str, payload: dict[str, str]) -> Any:
        """The only way to change something. Everything else, such as closing an issue, is refused."""
        for allowed, pattern, fields in WRITES:
            match = pattern.fullmatch(path)
            if method == allowed and match and match.group(1) in REPOSITORIES and set(payload) == fields:
                return self._call(method, path, payload)
        raise IssueError(f"{method} {path} with {', '.join(sorted(payload))} is not an allowed change")


def parse_reference(text: str) -> tuple[str, int]:
    match = REFERENCE.fullmatch(text)
    if not match:
        raise ValueError(f"expected OWNER/REPOSITORY#NUMBER, not {text}")
    if match.group(1) not in REPOSITORIES:
        raise ValueError(f"repository {match.group(1)} is not in the list of allowed repositories")
    return match.group(1), int(match.group(2))


def read_issue(github: Github, repository: str, number: int) -> dict[str, Any]:
    issue = github.read(f"repos/{repository}/issues/{number}")
    if "pull_request" in issue:
        raise IssueError(f"{repository}#{number} is a pull request")
    if issue.get("author_association") not in AUTHORS:
        raise IssueError(f"the author of {repository}#{number} is not a member of the project")
    return issue


def checklist(body: str) -> list[dict[str, Any]]:
    """Return the checklist items with their line numbers. Examples in code blocks are not items."""
    items: list[dict[str, Any]] = []
    seen: Counter[tuple[str, str]] = Counter()
    section = fence = ""
    for number, line in enumerate(body.splitlines()):
        mark = FENCE.match(line)
        if fence:
            if mark and mark.group(1).startswith(fence):
                fence = ""
            continue
        if mark:
            fence = mark.group(1)
        elif match := HEADING.fullmatch(line):
            section = match.group(1)
        elif match := CHECKBOX.fullmatch(line):
            text = match.group(4)
            seen[section, text] += 1
            items.append(
                {
                    "section": section, "text": text, "occurrence": seen[section, text],
                    "checked": match.group(2) != " ", "line": number,
                }
            )
    return items


def identity(item: dict[str, Any]) -> tuple[str, str, int]:
    return item["section"], item["text"], item["occurrence"]


def tick(body: str, wanted: set[tuple[str, str, int]]) -> tuple[str, list[tuple[str, str, int]]]:
    """Tick the wanted items that are open, and leave every other character as it is."""
    lines = body.splitlines(keepends=True)
    ticked = []
    for item in checklist(body):
        if identity(item) in wanted and not item["checked"]:
            lines[item["line"]] = OPEN_BOX.sub(r"\g<1>x\g<2>", lines[item["line"]], count=1)
            ticked.append(identity(item))
    return "".join(lines), ticked


def plan_path(repository: str, number: int) -> Path:
    return lab.state_path().parent / "issues" / f"{repository.replace('/', '_')}_{number}.json"


def make_plan(github: Github, repository: str, number: int, commit: str) -> dict[str, Any]:
    """Write the plan file. The classification of items that did not change is kept."""
    issue = read_issue(github, repository, number)
    path = plan_path(repository, number)
    kept: dict[tuple[str, str, int], dict[str, Any]] = {}
    defects: dict[str, str] = {}
    if path.is_file():
        old = json.loads(path.read_text(encoding="utf-8"))
        kept = {identity(item): item for item in old["items"]}
        defects = old.get("known_defects", {})
    items = []
    for item in checklist(issue.get("body") or ""):
        entry = {key: item[key] for key in ("section", "text", "occurrence")}
        before = kept.get(identity(item), {})
        entry.update(needs=before.get("needs", []))
        entry.update({key: before.get(key, "") for key in ("human", "not_applicable", "note")})
        items.append(entry)
    if not items:
        raise IssueError(f"{repository}#{number} has no checklist")
    plan = {
        "schema": SCHEMA, "issue": f"{repository}#{number}", "title": issue["title"], "commit": commit,
        "known_defects": defects, "items": items,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(plan, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {**plan, "plan": str(path)}


def load_plan(path: Path, reference: str, scenarios: dict[str, dict[str, Any]]) -> dict[str, Any]:
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"no plan was found at {path}; run issue plan first") from None
    if plan.get("schema") != SCHEMA or plan.get("issue") != reference:
        raise ValueError(f"{path} is not a plan for {reference}")
    if not re.fullmatch(r"[0-9a-f]{40}", plan.get("commit", "")):
        raise ValueError("the commit of the plan must be a full commit hash")
    for item in plan["items"]:
        label = f"item '{item['text'][:60]}'"
        if sum(bool(item.get(key)) for key in ("needs", "human", "not_applicable")) > 1:
            raise ValueError(f"{label}: use only one of needs, human, and not_applicable")
        for need in item.get("needs", []):
            check_need(need, label, scenarios)
    for need, issue in plan.get("known_defects", {}).items():
        check_need(need, "known_defects", scenarios)
        if not REFERENCE.fullmatch(issue):
            raise ValueError(f"known_defects: {issue} is not an issue reference")
    return plan


def check_need(need: str, label: str, scenarios: dict[str, dict[str, Any]]) -> None:
    match = NEED.fullmatch(need)
    if not match:
        raise ValueError(f"{label}: expected scenario:NAME@TARGET, program:NAME@TARGET, or check:NAME, not {need}")
    kind, name, target, _ = match.groups()
    if kind == "scenario":
        if name not in scenarios:
            raise ValueError(f"{label}: unknown scenario {name}")
        if target not in scenarios[name]["targets"]:
            raise ValueError(f"{label}: scenario {name} does not cover {target}")


class Evidence:
    """Finds what was recorded for one commit. Nothing that a session merely claims can pass."""

    def __init__(self, commit: str, scenarios: dict[str, dict[str, Any]], folder: Path, github: Github) -> None:
        self.commit = commit
        self.scenarios = scenarios
        self.github = github
        self._runs = [self._summary(path) for path in sorted(folder.glob("*/summary.json"))]
        self._checks: list[dict[str, Any]] | None = None

    @staticmethod
    def _summary(path: Path) -> dict[str, Any]:
        try:
            summary = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        parts = path.parent.name.split("-")
        # The full folder name holds the device ID, which stays on this computer.
        return {**summary, "run": f"{parts[0]}-{parts[-1]}"} if isinstance(summary, dict) else {}

    def find(self, need: str) -> dict[str, Any]:
        kind, name, target, check = NEED.fullmatch(need).groups()  # type: ignore[union-attr]
        found = self._check(check) if check else self._recorded(kind, name, target)
        return {"need": need, **found}

    def _check(self, name: str) -> dict[str, Any]:
        if self._checks is None:
            try:
                self._checks = self.github.pages(f"repos/{FIRMWARE}/commits/{self.commit}/check-runs", "check_runs")
            except IssueError as error:
                return {"result": "blocked", "reason": f"the CI checks could not be read: {error}"}
        runs = [run for run in self._checks if run["name"] == name]
        if not runs:
            return {"result": "blocked", "reason": "CI has no such check for this commit"}
        states = {run["conclusion"] or run["status"] for run in runs}
        if states == {"success"}:
            return {"result": "pass", "reason": "", "url": runs[0]["html_url"]}
        failed = states & {"failure", "timed_out", "startup_failure"}
        reason = f"the check ended with {', '.join(sorted(states))}"
        return {"result": "fail" if failed else "blocked", "reason": reason, "url": runs[0]["html_url"]}

    def _recorded(self, kind: str, name: str, target: str) -> dict[str, Any]:
        runs = [run for run in self._runs if self._matches(run, kind, name, target)]
        finished = [run for run in runs if run["result"] in ("pass", "fail")]
        if not finished:
            reasons = "; ".join(runs[-1]["reasons"]) if runs else f"it was not run on {target} with this commit"
            return {"result": "blocked", "reason": reasons, "runs": len(runs), "failures": 0}
        failures = [run for run in finished if run["result"] == "fail"]
        shown = (failures or finished)[-1]
        return {
            "result": "fail" if failures else "pass",
            "reason": "; ".join(shown["reasons"]),
            "runs": len(finished),
            "failures": len(failures),
            "run": shown["run"],
            "evidence": shown.get("evidence", []),
            "build_id": shown.get("build_id", ""),
        }

    def _matches(self, run: dict[str, Any], kind: str, name: str, target: str) -> bool:
        source = run.get("source") or {}
        if source.get("commit") != self.commit or source.get("dirty") is not False or run.get("target") != target:
            return False
        if kind == "scenario":
            used = run.get("scenario") or {}
            # A run of an older version of the file proves something else.
            return used.get("name") == name and used.get("sha256") == self.scenarios[name]["sha256"]
        if run.get("kind") != "run" or Path(run.get("program", "").replace("\\", "/")).stem != name:
            return False
        # A test program that was stopped has not reported its result.
        return run["result"] != "pass" or run.get("exit_code") == 0


def worst(results: Iterable[str]) -> str:
    return min(results, key=RANK.index)


def classify(item: dict[str, Any], planned: dict[str, Any] | None, evidence: Evidence) -> dict[str, Any]:
    result: dict[str, Any] = {key: item[key] for key in ("section", "text", "occurrence", "checked")}
    result.update(needs=[], note=(planned or {}).get("note", ""))
    if planned is None:
        return {**result, "result": "blocked", "reason": "the item is new or changed, and is not in the plan"}
    if planned.get("human"):
        return {**result, "result": "needs_human", "reason": planned["human"]}
    if planned.get("not_applicable"):
        return {**result, "result": "not_applicable", "reason": planned["not_applicable"]}
    if not planned.get("needs"):
        return {**result, "result": "blocked", "reason": "nothing in the lab covers this item yet"}
    result["needs"] = [evidence.find(need) for need in planned["needs"]]
    return {**result, "result": worst(need["result"] for need in result["needs"]), "reason": ""}


class Reporter:
    def __init__(
        self, github: Github, plan: dict[str, Any], scenarios: dict[str, dict[str, Any]], runs: Path, known: Iterable[str]
    ) -> None:
        self.github = github
        self.plan = plan
        self.scenarios = scenarios
        self.repository, self.number = parse_reference(plan["issue"])
        self.evidence = Evidence(plan["commit"], scenarios, runs, github)
        self.redactor = Redactor()
        for value in known:
            self.redactor.learn_value(value)

    def clean(self, text: str) -> str:
        """Make any text safe to publish: no secrets, no local details, and no Markdown of its own."""
        text = self.redactor.text(" ".join(text.split()))
        for pattern, replacement in PRIVATE:
            text = pattern.sub(replacement, text)
        text = "".join(character for character in text if character.isprintable()).replace("`", "'")
        if len(text) > MAX_TEXT:
            text = text[:MAX_TEXT] + "..."
        return "`" + text.replace("|", "\\|") + "`" if text else ""

    def evaluate(self) -> dict[str, Any]:
        issue = read_issue(self.github, self.repository, self.number)
        planned = {identity(item): item for item in self.plan["items"]}
        items = [
            classify(item, planned.get(identity(item)), self.evidence) for item in checklist(issue.get("body") or "")
        ]
        if not items:
            raise IssueError(f"{self.plan['issue']} has no checklist")
        return {"state": issue["state"], "items": items, "defects": self.defects(items)}

    def defects(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        failed = {need["need"]: need for item in items for need in item["needs"] if need["result"] == "fail"}
        found = []
        for name, need in sorted(failed.items()):
            kind, scenario, target, _ = NEED.fullmatch(name).groups()  # type: ignore[union-attr]
            defect = {"need": name, "issue": "", "action": "none", "why": ""}
            known = self.plan.get("known_defects", {}).get(name, "")
            if kind == "scenario" and not known:
                entries = self.scenarios[scenario].get("known_issues", [])
                known = next((entry["issue"] for entry in entries if target in entry["targets"]), "")
            if known:
                defect.update(issue=known, why="already reported")
            elif kind != "scenario":
                defect["why"] = "only scenarios describe a defect well enough to file it"
            elif need["failures"] < MIN_FAILURES:
                defect["why"] = f"seen once; run it again, because a defect needs {MIN_FAILURES} failed runs"
            else:
                defect["action"] = "file"
                title, body = self.defect_text(scenario, target, need)
                defect.update(title=title, body=body)
            found.append(defect)
        return found

    def defect_text(self, scenario: str, target: str, need: dict[str, Any]) -> tuple[str, str]:
        body = [
            defect_mark(need["need"]),
            "## Summary",
            "",
            f"The lab scenario `{scenario}` fails on `{target}`.",
            "",
            f"- Expected: {self.scenarios[scenario]['covers']}",
            f"- Seen: {self.clean(need['reason'])}",
            f"- Failed in {need['failures']} of {need['runs']} runs",
            f"- Commit: {self.plan['commit']}, build `{need['build_id']}`",
            f"- Last failed run: `{need['run']}`",
            "",
            "## Reproduction",
            "",
            "From `ciot_kb`, with this commit checked out in `ciot_c`:",
            "",
            "```text",
            f"python tools/ciot_lab.py scenario run {scenario}"
            + ("" if target in lab.HOST_TARGETS else " --device <id> --owner <owner> --bind <address>"),
            "```",
            "",
            f"Found while validating {self.plan['issue']}. Filed by the CIOT test lab; the cause was not analyzed.",
        ]
        return f"lab: {scenario} fails on {target}", "\n".join(body) + "\n"

    def comment(self, items: list[dict[str, Any]], defects: list[dict[str, Any]]) -> str:
        counts = Counter(item["result"] for item in items)
        lines = [
            REPORT_MARK,
            "## Lab validation",
            "",
            f"Tested commit: {self.plan['commit']}. "
            + ", ".join(f"{counts[name]} `{name}`" for name in ("pass", "fail", "blocked", "needs_human", "not_applicable")),
            "",
            "| # | Item | Result | Basis |",
            "|---|---|---|---|",
        ]
        for number, item in enumerate(items, 1):
            basis = [self.basis(need) for need in item["needs"]]
            basis += [self.clean(text) for text in (item["reason"], item["note"]) if text]
            lines.append(f"| {number} | {self.clean(item['text'])} | `{item['result']}` | {'<br>'.join(basis)} |")
        if defects:
            lines += ["", "### Failures", ""]
            for defect in defects:
                text = defect["issue"] or ("a defect issue will be filed" if defect["action"] == "file" else "not filed")
                lines.append(f"- {self.clean(defect['need'])}: {text}{' (' + defect['why'] + ')' if defect['why'] else ''}")
        lines += [
            "",
            "Only items with result `pass` are ticked. `blocked` says nothing about the firmware. "
            "The evidence of each run is kept on the lab computer under the run name.",
        ]
        return "\n".join(lines) + "\n"

    def basis(self, need: dict[str, Any]) -> str:
        text = f"{self.clean(need['need'])}: `{need['result']}`"
        if need.get("run"):
            text += f", run `{need['run']}`"
        if need.get("evidence"):
            text += f", {', '.join(need['evidence'])}"
        if need.get("failures") and need["runs"] > need["failures"]:
            text += f", failed in {need['failures']} of {need['runs']} runs"
        if need.get("url"):
            text += f", [CI]({need['url']})"
        return text + (f", {self.clean(need['reason'])}" if need["reason"] else "")

    def publish(self, found: dict[str, Any]) -> dict[str, Any]:
        if found["state"] != "open":
            raise IssueError(f"{self.plan['issue']} is closed; only a preview is possible")
        login = self.github.read("user")["login"]
        for defect in found["defects"]:
            if defect["action"] == "file":
                self.file_defect(defect, login)
        path = f"repos/{self.repository}/issues/{self.number}"
        body = self.comment(found["items"], found["defects"])
        # Only an own comment is replaced: anyone can write the marker.
        old = next(
            (
                entry for entry in self.github.pages(f"{path}/comments")
                if entry["user"]["login"] == login and entry["body"].startswith(REPORT_MARK)
            ),
            None,
        )
        if old:
            comment = self.github.write("PATCH", f"repos/{self.repository}/issues/comments/{old['id']}", {"body": body})
        else:
            comment = self.github.write("POST", f"{path}/comments", {"body": body})
        return {"comment": comment["html_url"], "updated": bool(old), "ticked": self.tick_items(path, found["items"])}

    def file_defect(self, defect: dict[str, Any], login: str) -> None:
        mark = defect_mark(defect["need"])
        for issue in self.github.pages(f"repos/{FIRMWARE}/issues?state=all&creator={login}"):
            if (issue.get("body") or "").startswith(mark):
                closed = issue["state"] == "closed"
                defect["why"] = "closed before, but it fails again" if closed else "already reported"
                break
        else:
            issue = self.github.write(
                "POST", f"repos/{FIRMWARE}/issues", {"title": defect["title"], "body": defect["body"]}
            )
            defect["why"] = "filed now"
        defect.update(action="none", issue=f"{FIRMWARE}#{issue['number']}")

    def tick_items(self, path: str, items: list[dict[str, Any]]) -> list[str]:
        wanted = {identity(item) for item in items if item["result"] == "pass"}
        # Read again right before the change, so that an edit made during the run is kept.
        body = read_issue(self.github, self.repository, self.number).get("body") or ""
        changed, ticked = tick(body, wanted)
        if ticked:
            self.github.write("PATCH", path, {"body": changed})
        return [text for _, text, _ in ticked]


def defect_mark(need: str) -> str:
    return f"<!-- ciot-lab-defect {need} -->"


def make_report(reporter: Reporter, publish: bool) -> dict[str, Any]:
    found = reporter.evaluate()
    published = reporter.publish(found) if publish else None
    comment = reporter.comment(found["items"], found["defects"])
    path = plan_path(reporter.repository, reporter.number).with_suffix(".md")
    path.write_text(comment, encoding="utf-8")
    return {
        "result": worst(item["result"] for item in found["items"]),
        "issue": reporter.plan["issue"],
        "commit": reporter.plan["commit"],
        "created_at": datetime.now(timezone.utc).isoformat(),
        "items": found["items"],
        "defects": found["defects"],
        "comment_file": str(path),
        "published": published,
    }
