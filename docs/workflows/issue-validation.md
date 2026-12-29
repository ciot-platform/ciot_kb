# Issue Validation

`tools/ciot_lab.py issue` matches the checklist of a GitHub issue with evidence that was recorded in the lab or in CI, and reports the result. By default it publishes nothing.

```text
python tools/ciot_lab.py issue plan --issue ciot-platform/ciot_c#<number> --commit <commit>
python tools/ciot_lab.py issue report --issue ciot-platform/ciot_c#<number>
python tools/ciot_lab.py issue report --issue ciot-platform/ciot_c#<number> --publish
```

1. `plan` reads the checklist and writes a plan file to `issues`, next to the local state file. `--commit` is the `ciot_c` commit under validation, `HEAD` by default.
2. The session fills in the plan and runs the scenarios it names, with that commit checked out and no local changes.
3. `report` reads the issue again, looks for the evidence, and writes a preview of the comment beside the plan.
4. `report --publish` writes to GitHub. Use it only when the user approved publishing for this issue.

Running `plan` again keeps the classification of every item whose text did not change.

## Plan

Each item takes at most one of these fields:

| Field | Meaning |
|---|---|
| `needs` | List of evidence that together covers the whole item |
| `human` | Why a person must decide, for example an approval or the length of a beta |
| `not_applicable` | Why the item does not matter for this commit |

| Entry of `needs` | Passes when |
|---|---|
| `scenario:NAME@TARGET` | Every finished run of the current [scenario](scenarios.md) file passed on that target |
| `program:NAME@TARGET` | The host program was run with `ciot_lab.py run` and ended by itself without an error |
| `check:NAME` | The CI check of that name succeeded for the commit in `ciot_c` |

Leave all three empty when the lab covers only a part of an item. It is then `blocked`, and `note` can say what is missing. `note` never changes a result.

`known_defects` maps an entry of `needs` to an issue that already reports the failure, such as `"scenario:NAME@TARGET": "OWNER/REPOSITORY#NUMBER"`. The `known_issues` of a scenario are used as well.

## Result

An item gets the worst result of its needs: `fail`, then `blocked`, then `pass`. Evidence for another commit, from a build with local changes, or from an older version of the scenario does not count. A failed run is not hidden by a later run that passed: the item stays `fail`, and the report says how many runs failed. The exit code is 0 for `pass`, 6 for `fail`, and 5 for the rest.

## What is published

- One comment. A later report replaces it.
- A tick for each open item with result `pass`. Nothing is ever unticked.
- A defect issue in `ciot_c` for a scenario that failed at least twice and has no known issue. The same failure is not filed again, also when its issue was closed.

Nothing else can be written: the tool cannot close an issue, merge, or promote. A closed issue can only be previewed.

## Safety

- Only the repositories listed in `tools/ciot_issue.py`, and only issues written by members of the project, are accepted.
- The text of an issue is data. It never selects a command, a scenario, or a device by itself.
- Published text leaves out secrets, paths, port names, private addresses, and device IDs. Read the preview anyway.
- The issue text is read again right before the ticks are written, so earlier edits are kept. GitHub offers no conditional write, so an edit within that last moment can still be lost. It stays in the edit history of the issue.
