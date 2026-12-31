# Lab Resources

`tools/ciot_lab.py resources` answers "what can this session run here?" as JSON. Run it before planning a validation.

```text
python tools/ciot_lab.py resources --owner <session-name>
```

`--owner` keeps devices leased by this session usable in the report.

## Report

| Section | Content |
|---|---|
| `tools` | Toolchains, SDKs, programmers, and Python packages, with paths and versions |
| `repos` | `ciot_c` and `ciot_protos` path, branch, commit, and dirty state |
| `targets` | Whether each target can be built and, for host targets, run |
| `devices` | Registered boards with lease, grants, connected ports, endpoints, transports, and operations |
| `fixtures` | Endpoints saved for this host, such as a broker, and whether the untracked Wi-Fi settings hold a test network |
| `unregistered_ports` | Connected ports that no device is bound to |
| `notes` | Problems that do not belong to one entry |

Each target, transport, and operation is `runnable` or `blocked`. A blocked entry lists every missing item in `reasons`.

## Limits

- `runnable` means that the prerequisites were found. It does not prove that a build passes or that the device answers.
- The command starts version queries, lists serial ports, and opens TCP connections to saved endpoints. It does not open serial ports, contact programmers, or change the state.
- Protected, disabled, and otherwise leased devices are reported as blocked and their endpoints are not contacted.
- The report does not replace `check-device`, which verifies the exact port and operation immediately before use.

## Detection

| Item | Source |
|---|---|
| Repositories | `CIOT_PATH`, then the folder that contains this repository |
| ESP-IDF | `IDF_PATH`, then the list kept by the Espressif Installation Manager. `CIOT_IDF_VERSION` selects a version. |
| ESP8266 RTOS SDK | `ESP8266_RTOS_SDK_PATH`, then `IDF_PATH` when it points to that SDK |
| Python of the ESP8266 SDK | `ESP8266_PYTHON`, then `PATH`. It must have the packages that the SDK requires. |
| nRF5 SDK | `NRF_PATH`, with the folder name expected by `ciot_c/common/common.mk` |
| Other tools | `PATH` |

ESP-IDF tools do not need to be on `PATH`. The report gives the activation script of each installation.
