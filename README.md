# CIOT Knowledge Base

Task-oriented knowledge and agent skills for CIOT C firmware development.

## Scope

The MVP covers:

- Windows host builds and execution;
- Linux and WSL host builds and execution;
- ESP32 builds, UART programming, execution, and monitoring;
- nRF52 PCA10040 builds, programming, execution, and DFU;
- CIOT Core and interface interaction over UART, HTTP, and MQTT;
- OTA on supported targets and nRF52 DFU as a separate workflow;
- an autonomous test lab: build, flash, control, and validate boards and host programs with recorded evidence.

This repository contains CIOT platform knowledge. It must not contain Prodaq product knowledge, credentials, real device identifiers, or local serial-port state.

## Language

All CIOT documentation, examples, issue templates, and skill instructions in this repository must be written in English. Keep code symbols, commands, and repository paths exactly as defined by the source project.

## Knowledge-base principle

The KB describes purpose, workflows, prerequisites, invariants, and failure handling. It indexes canonical definitions instead of copying them.

Do not copy into this repository:

- complete C structures or protobuf schemas;
- generated protobuf code;
- complete enum inventories;
- long API signatures;
- implementation source copied from another repository.

Name the symbol and link to the canonical `.proto`, `.h`, `.c`, CMake, Make, or example file where its current definition can be inspected.

## Start here

- [Lab protection for AI sessions](docs/workflows/lab-protection.md)
- [KB index](docs/index.md)
- [KB authoring policy](docs/policies.md)
- [Capability matrix](docs/capabilities.md)
- [Serial-port state policy](docs/workflows/serial-port.md)
- [Agent skills](skills/index.md)
- [Hardware discovery workflow](docs/workflows/hardware-discovery.md)
- [Test scenarios](docs/workflows/scenarios.md)
- [Issue validation](docs/workflows/issue-validation.md)

## Canonical repositories

- CIOT C: <https://github.com/ciot-platform/ciot_c>
- CIOT protocols: <https://github.com/ciot-platform/ciot_protos>
- Tracking issue: <https://github.com/ciot-platform/ciot_c/issues/111>

## Status

The repository is an MVP implementation. Support levels in the capability matrix are evidence-based. A missing or disabled backend is marked `not_supported` or `partial`, never silently treated as working.

## Cross-platform requirement

Operational tools and shared skills must work on both Windows and Linux. WSL must be handled as a distinct Linux host profile when serial or debugger access differs from native Windows. Platform-specific commands may branch internally, but the same user workflow, state schema, no-fallback serial policy, and exit semantics must remain consistent.
