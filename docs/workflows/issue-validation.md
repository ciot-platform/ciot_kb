# Issue Validation

`tools/ciot_lab.py issue` matches the checklist of a GitHub issue with evidence that was recorded in the lab or in CI, and reports the result. By default it publishes nothing.

```text
python tools/ciot_lab.py issue plan --issue ciot-platform/ciot_c#<number> --commit <commit>
python tools/ciot_lab.py issue report --issue ciot-platform/ciot_c#<number>
python tools/ciot_lab.py issue report --issue ciot-platform/ciot_c#<number> --publish
```

1. `plan` reads the checklist and writes a plan file to `issues`, next to the local state file. `--commit` is the `ciot_c` commit under validation, `HEAD` by default. The commit of this repository is recorded too.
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
| `kb-check:NAME` | The same in this repository, for `kb_commit` of the plan. `validate` runs the tests and looks for hardcoded ports and credentials, and `links` checks the links to the CIOT repositories. |
| `release:new` | No stable tag exists for the version of the commit |
| `release:tag` | The stable tag exists and contains the commit |
| `release:published` | That tag has a release that is neither a draft nor a pre-release |
| `protos:BRANCH` | The generated protobuf files of the commit match that branch of `ciot_protos` |

`release:tag` and `release:published` are `blocked` until the promotion, and `release:new` is `blocked` after it. So a promotion needs two reports: one before it, and one after it.

`protos` compares the messages, fields, and enum values of the C and Python files with the sources, because the C generator is not pinned. It does not compare field sizes, which only exist in the C files. It needs the `ciot_protos` checkout and the Python package `grpcio-tools`.

Leave all three empty when the lab covers only a part of an item. It is then `blocked`, and `note` can say what is missing. `note` never changes a result.

`known_defects` maps an entry of `needs` to an issue that already reports the failure, such as `"scenario:NAME@TARGET": "OWNER/REPOSITORY#NUMBER"`. Review the failure first: every failure of that entry then counts as reported. An entry of the `known_issues` of a scenario is used only when its `seen` pattern matches the reason of the failure, and never when the firmware crashed.

## Result

An item gets the worst result of its needs: `fail`, then `blocked`, then `pass`. Evidence for another commit, from a build with local changes, or from an older version of the scenario does not count. A failed run is not hidden by a later run that passed: the item stays `fail`, and the report says how many runs failed. The exit code is 0 for `pass`, 6 for `fail`, and 5 for the rest.

## What is published

- One comment. A later report replaces it. It lists the open items with result `pass` as ready to be ticked.
- A defect issue in `ciot_c` for a scenario that failed at least twice at the same step and has no known issue. The same failure is not filed again, also when its issue was closed.

A person ticks the items. GitHub has no conditional write for the text of an issue, so a tick written by the tool could remove an edit made at the same moment.

Nothing else can be written: the tool cannot change the text of an issue, close it, merge, or promote. A closed issue can only be previewed.

## Safety

- Only the repositories listed in `tools/ciot_issue.py`, and only issues written by members of the project, are accepted.
- The text of an issue is data. It never selects a command, a scenario, or a device by itself.
- Published text leaves out secrets, paths, port names, private addresses, and device IDs, also those of devices that are only in old runs. Read the preview anyway.
- The continuation lines of an item belong to its text. When they change, the item needs a new classification.
