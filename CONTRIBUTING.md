# Contributing

## Language

Write all CIOT documentation, skill text, comments, and examples in English. Use the original spelling for source symbols, commands, file names, and protocol fields.

## Keep the KB stable

Prefer durable guidance and source indexes over copied implementation details.

Allowed:

- naming a type, function, macro, or protocol message;
- describing lifecycle and invariants;
- linking to the file containing the current definition;
- showing a small task-oriented command or request example.

Not allowed:

- copying complete structures or protobuf schemas;
- duplicating generated files;
- copying large source fragments;
- committing a real serial port, credential, token, certificate, firmware binary, or secret.

## Add a source reference

Every technical claim should identify at least one canonical source in `ciot_c` or `ciot_protos`. Prefer repository URLs with a branch or commit when a statement depends on a specific revision.

## Validate a change

1. Run `python tools/validate_kb.py`, and `python tools/check_links.py` when a link to another CIOT repository changed.
2. Confirm links and symbol references resolve.
3. Confirm examples contain no real port, secret, or copied schema.
4. Update the capability matrix when support changes.
5. Keep Prodaq-specific content out of this repository.

## Skills

Store project skills in `.github/skills/<skill-name>/SKILL.md`. The folder name and the `name` frontmatter field must match. A description must state when the skill should be used. Keep source details in references loaded only when needed.

## Cross-platform tooling

Shared tools and skills must support Windows and Linux. Do not add a Windows-only or Linux-only workflow without an explicit counterpart or a documented unsupported capability in the matrix. Test state handling and output behavior on both operating-system paths, including WSL where USB access differs.
