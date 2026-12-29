# CIOT KB repository instructions

- Write all CIOT documentation, KB entries, and skill instructions in English.
- Keep knowledge factual and index implementation details from `ciot_c` and `ciot_protos`; do not copy complete structures, protobufs, generated files, or large implementations.
- Keep Prodaq-specific knowledge, credentials, products, and endpoints out of this repository.
- Never hardcode or infer a serial port. Ask once only when no saved selection exists, persist it outside Git, and reuse it until the user explicitly requests reconfiguration.
- Never fall back to a different serial port when the saved port is unavailable.
- Treat ESP32 OTA and nRF52 DFU as separate workflows.
- Mark unsupported or feature-disabled behavior honestly in the capability matrix.
- Before erase, recover, flash, reset, DFU, OTA, GPIO, or configuration changes, run `check-device` for that exact operation. A recorded autonomy grant authorizes it without a new confirmation. Without a grant, stop and ask the user; never record a grant or remove protection on your own initiative.
- Never change eFuses, secure boot, flash encryption, or readback protection. These operations are irreversible and no grant covers them.
- Shared tools and skills must work on Windows and Linux; platform-specific branches must preserve the same workflow, state schema, no-fallback policy, and exit semantics.
- Before using lab hardware, resolve a device ID and run the local protection check; protected or disabled devices are hard stops for AI sessions.
