# Scenarios

A scenario is a reviewed JSON file in `scenarios/` that describes one validation: build, deploy, act through the CIOT API, check, clean up. `tools/ciot_lab.py scenario` runs it on this host or on a registered board.

```text
python tools/ciot_lab.py scenario list
python tools/ciot_lab.py scenario run core-read http-client
python tools/ciot_lab.py scenario run --suite mqtt --device <id> --owner <owner> --bind <address>
```

| Option | Meaning |
|---|---|
| `--suite` | Runs every scenario of one suite |
| `--device`, `--owner` | Registered board and lease owner. Without them, a host program is tested. |
| `--transport` | How to reach the board: `uart`, the default, or `http` |
| `--profile` | Saved serial profile, or HTTP endpoint with `--transport http`. Programming uses the same serial profile, and `runtime` with `http`. |
| `--bind` | Address of this host on the test network. Fixtures for a board need it. |
| `--input NAME=VALUE` | Value that the scenario asks for, for example a free static address |
| `--reuse-build` | Skips the build when the same commit, without local changes, was already built, and the flash when the board already runs that build |

## Order of a run

1. All selected files are checked before the first one runs.
2. Grants, pins, inputs, tools, and network settings are checked. If one is missing, the result is `blocked` and nothing is touched.
3. The board is leased. A lease that the session already has is extended and kept.
4. The steps run in order and stop at the first problem. After `deploy`, the running `build_id` must be the one of the build manifest.
5. The cleanup always runs, also after a failure, a timeout, or an interruption: the cleanup steps, then the fixtures and the host program stop, and a changed board restarts if `reset` is granted.

Only the steps listed below exist. A scenario cannot run a command, name a real pin, erase a board, or change its protection.

## Result

| `result` | Exit code | Meaning |
|---|---|---|
| `pass` | 0 | Every step passed, at least one of them with evidence, and the cleanup worked |
| `blocked` | 5 | Something needed was missing, the run was interrupted, or the cleanup failed. Nothing is known about the firmware. |
| `not_applicable` | 5 | The scenario does not cover this target |
| `fail` | 6 | The firmware did not do what the scenario expects. `known_issues` lists reported defects that may explain it. |

With several scenarios, the worst result decides: `fail`, then `blocked`, then `pass`. The [evidence bundle](run-evidence.md) has one entry for each step.

## Evidence levels

| Level | Who noticed the effect |
|---|---|
| `physical` | An instrument outside the board. No step provides it yet. |
| `observed` | Another peer: a fixture received the request or message |
| `api_reported` | The firmware itself |
| `simulated` | The firmware, on a target whose driver does not reach real hardware |

## File

| Field | Content |
|---|---|
| `schema` | `1` |
| `name`, `suite` | Lowercase names. `name` is also the file name. |
| `covers` | The behavior that a `pass` proves |
| `targets` | Targets that it can run on |
| `steps`, `cleanup` | Lists of steps. `cleanup` is optional. |
| `inputs` | Optional. Names and descriptions of values given with `--input`. An address needs `ip` in its name. |
| `known_issues` | Optional. `issue`, `targets`, and `effect` of open defects. They never change the result. `seen` is a regular expression for the first failure reason, taken from a recorded run. Without it, [issue validation](issue-validation.md) does not count a failure as already reported. |
| `transport` | Optional. `uart` or `http`, when only one works. |
| `timeout_seconds` | Optional, 600 by default and 3600 at most |

Every step has `do`, and can have `note` and `on` (`board` or `host`) to limit it to one kind of target.

| `do` | Fields | Effect |
|---|---|---|
| `build` | `fresh` | Builds the testbench. `fresh` ignores `--reuse-build`. |
| `deploy` | | Flashes the board, or starts the host program |
| `check_build` | `within` | Requires that the last build is running, for example after an update |
| `read` | `iface`, `data`, `expect` or `expect_error`, `within`, `via` | Reads `config`, `status`, or `info` |
| `send` | `iface`, `data`, `expect` or `expect_error`, `seconds`, `via` | Sends a configuration or request |
| `burst` | `iface`, `data`, `count`, `min_ok`, `min_busy`, `over`, `port` | Sends the same read on many HTTP connections at once. `over` (`WIFI` or `ETH`) uses the address that the board reports. |
| `expect_log` | `pattern`, `within` | Requires a log line since the start of the previous step |
| `gpio_configure`, `gpio_set` | `pins`, `blink_ms` | Same as the [`gpio` command](hardware-control.md) |
| `restart`, `reset` | | Restarts a board through the API, or with its debug connection |
| `fixture_start` | `id`, `kind`, `serve` | Starts a [fixture](network-fixtures.md). `"serve": "app"` offers the built application image. |
| `fixture_set` | `id`, `faults`, `online` | Causes or ends a network failure |
| `fixture_events` | `id`, `event`, `where`, `min`, `max`, `within` | Counts what the fixture received |
| `wait` | `seconds` | Waits |

`data` of `send` uses the field names of the message in `ciot_protos`. Bytes are a text, `{"hex": "..."}`, or `{"ip": "..."}`. Paths in `expect` start inside the data of the interface, such as `status.state`, and are compared with a value or with `min`, `max`, `not`, `match`, `size`, `hex`, or `ip`. The expectation must fit the type of the field: enum names are checked by `scenario list`, and lists need an index, such as `info.ifaces.0`, or `size`. A field that the answer does not have never matches.

Grants, safe pins, and the lease are checked for all steps before the build, and again right before each step that changes something.

`via` sends the request through an MQTT fixture. Its topics are named from the device side, as in the MQTT client configuration.

Placeholders: `${host}`, `${run}` (a random text for unique names), `${pin1}`, `${pin2}`, ... (declared safe pins), `${wifi.ssid}`, `${wifi.password}`, `${inputs.<name>}`, and `${<fixture>.url}`, `.host`, `.port`, `.app_url`.

## Suites

| Suite | Scenario | Targets | Last result |
|---|---|---|---|
| `core` | `core-read` | all with a testbench | Windows, ESP32: `pass` |
| `core` | `core-busy-host` | Windows, Linux, WSL | Windows: `fail` in every run, [ciot_c#153](https://github.com/ciot-platform/ciot_c/issues/153) |
| `core` | `core-busy-wifi` | ESP32, ESP32-S3 | not run |
| `sys` | `sys-restart` | ESP32, ESP32-S3, nRF52 | ESP32: `pass` |
| `uart` | `uart-link` | ESP32, ESP32-S3, nRF52 | ESP32: `pass` |
| `gpio` | `gpio-output` | see `scenario list` | Windows: `pass`, `simulated`. ESP32: `pass`, `api_reported` |
| `http` | `http-client` | see `scenario list` | Windows: `pass`, `observed` |
| `mqtt` | `mqtt-publish` | see `scenario list` | Windows: `pass`, `observed` |
| `mqtt` | `mqtt-reconfigure` | see `scenario list` | Windows: `fail`, [ciot_c#166](https://github.com/ciot-platform/ciot_c/issues/166) |
| `mqtt` | `mqtt-reconnect` | see `scenario list` | Windows: `fail`, [ciot_c#155](https://github.com/ciot-platform/ciot_c/issues/155) |
| `ethernet` | `ethernet-static` | ESP32 with the default Ethernet pins | not run |
| `ota` | `ota-esp32` | ESP32, ESP32-S3 | not run |

The results are from commit `fafa24e` of `ciot_c` (0.30.0.2), which is not on the `develop` branch yet. Bundles stay on the computer that ran them, so repeat the scenario to get the evidence. The ESP32 results are from a development kit over UART, and no instrument measured its pins. The scenarios that need Wi-Fi have no result on a board yet, because the test network was not in range. On an ESP32-S3 board with only the native USB port connected, the testbench was flashed and started, but no scenario can run: the testbench speaks CIOT on UART 0 only. No Linux host has been used yet.

Update a row, and the [capability matrix](../capabilities.md) when it is affected, after a run on a new target or with a different result.

## Limits

- Only the testbench firmware of `ciot_c` can be deployed. A commit that does not contain it cannot be validated by a scenario.
- There is no nRF52 DFU scenario: nothing here delivers the update package. Use the [DFU workflow](nrf52-dfu.md).
- ESP8266 has no testbench, so every scenario is `not_applicable` or `blocked` there.
