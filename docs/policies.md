# KB Authoring Policy

## Purpose

The KB is an index and workflow guide, not a second implementation of the CIOT API.

## Language policy

All CIOT documentation and skill content in this repository is written in English. Source symbols, command names, and paths are not translated.

## Source of truth

Use these repositories as canonical sources:

- <https://github.com/ciot-platform/ciot_c>
- <https://github.com/ciot-platform/ciot_protos>

When a statement changes with implementation, link to the source rather than copying the current definition.

## Index granularity

A useful entry should include:

1. the workflow or capability;
2. supported targets;
3. preconditions;
4. task sequence;
5. expected result;
6. failure behavior;
7. canonical source links;
8. known limitations.

A useful entry should not include complete structures, generated protobufs, enum tables, or large source excerpts.

## Support status

Use exactly one of these states:

- `supported`: implemented and validated for the stated target;
- `partial`: available with documented limitations or incomplete validation;
- `not_supported`: disabled, stubbed, unavailable, or outside the target's hardware capability.

Do not infer support from the existence of a public header alone. Confirm the platform source, feature configuration, build source list, and validation evidence.

## Serial-port rule

The real serial port is local state outside Git. Ask once per device and profile, or per host target and profile, only when no saved value exists. There is no default and no fallback. Reconfigure only on explicit request.

## Autonomy rule

State-changing hardware operations are authorized by a per-device autonomy grant that the user confirmed once, not by a confirmation for each operation. Protection, disabled state, and another session's lease override every grant. Irreversible operations are never authorized. See [lab protection](workflows/lab-protection.md).

## Secrets and sensitive data

Never store credentials, tokens, private certificates, Wi-Fi keys, MQTT passwords, or real firmware artifacts in the KB repository.

## Review checklist

- Is the text in English?
- Is every changing definition indexed rather than copied?
- Does the capability state match current source and validation?
- Is every state-changing action gated by `check-device`?
- Is there any serial port, credential, secret, or Prodaq-specific detail?
