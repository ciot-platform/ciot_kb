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
| `--transport` | How to reach the board: `uart`, the default, or `http`. See [Board without UART 0](#board-without-uart-0). |
| `--profile` | Saved serial profile, or HTTP endpoint with `--transport http`. Programming uses the same serial profile, and `runtime` with `http`. |
| `--bind` | Address of this host on the test network. Fixtures for a board need it. |
| `--input NAME=VALUE` | Value that the scenario asks for, for example a free static address |
| `--reuse-build` | Skips the build when the same commit, without local changes, was already built, and the flash when the board already runs that build |

## Board without UART 0

The testbench speaks CIOT on UART 0. When only the native USB port of an ESP32-S3 is connected, use the network:

1. Create `examples/common/wifi_settings.local.h` in `ciot_c`, as its `docs/testbench.md` says.
2. Build with `--sdkconfig examples/testbench/esp32/sdkconfig.network` and flash the board. The log on the native USB port shows its address.
3. Save the address with `local_state.py set-endpoint --protocol http --port 5050 --path /v1/device`.
4. Run the scenarios with `--transport http`. For ESP32 targets it builds that same configuration.

The address usually comes from DHCP and can change. A board at that address with another `device_id` is refused; then save the new address with `--replace`. The image contains the network password and the API has no authentication, so use a test network only.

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

Every step has `do`, and can have `note`, `on` (`board` or `host`) to limit it to one kind of target, and `transport` (`uart` or `http`) to limit it to one way to reach a board. For example, a board used over `http` is already on the network, so the step that configures its Wi-Fi is only for `uart`. A skipped step changes the numbers of the next ones.

| `do` | Fields | Effect |
|---|---|---|
| `build` | `fresh` | Builds the testbench. `fresh` ignores `--reuse-build`. |
| `deploy` | | Flashes the board, or starts the host program |
| `check_build` | `within` | Requires that the last build is running, for example after an update |
| `read` | `iface`, `data`, `expect` or `expect_error`, `within`, `via` | Reads `config`, `status`, or `info` |
| `send` | `iface`, `data`, `expect` or `expect_error`, `seconds`, `via` | Sends a configuration or request |
| `flood` | `iface`, `data`, `count`, `via` | Sends reads over MQTT without waiting for the answers. It proves nothing by itself. |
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
| `core` | `core-read` | all with a testbench | Windows, WSL, ESP32, ESP32-S3, ESP8266: `pass` |
| `core` | `core-busy-host` | Windows, Linux, WSL | Windows: `fail` in every run, WSL: in 4 of 5, [ciot_c#153](https://github.com/ciot-platform/ciot_c/issues/153). In the other WSL run the requests did not collide (`blocked`). |
| `core` | `core-busy-wifi` | ESP32, ESP32-S3, ESP8266 | ESP32, ESP8266: `pass` |
| `sys` | `sys-restart` | ESP32, ESP32-S3, ESP8266, nRF52 | ESP32, ESP32-S3, ESP8266: `pass` |
| `uart` | `uart-link` | ESP32, ESP32-S3, ESP8266, nRF52 | ESP32, ESP8266: `pass` |
| `gpio` | `gpio-output` | see `scenario list` | Windows, WSL: `pass`, `simulated`. ESP32, ESP32-S3: `pass`, `api_reported`. ESP8266: not run, the bench board has no safe pins |
| `http` | `http-client` | see `scenario list` | Windows, WSL, ESP32, ESP32-S3: `pass`, `observed` |
| `mqtt` | `mqtt-publish` | see `scenario list` | Windows, WSL, ESP32, ESP32-S3, ESP8266: `pass`, `observed` |
| `mqtt` | `mqtt-reconfigure` | see `scenario list` | Windows, WSL: `fail`, [ciot_c#166](https://github.com/ciot-platform/ciot_c/issues/166). ESP32, ESP32-S3: `pass`, in 20 of 20 runs each. ESP8266: `pass` |
| `mqtt` | `mqtt-reconnect` | see `scenario list` | Windows, WSL: `fail`, [ciot_c#155](https://github.com/ciot-platform/ciot_c/issues/155). ESP32, ESP32-S3, ESP8266: `pass` |
| `mqtt` | `mqtt-publish-timeout` | ESP32, ESP32-S3, ESP8266 | ESP32, ESP32-S3, ESP8266: `pass`, `observed` |
| `ethernet` | `ethernet-static` | ESP32 with the default Ethernet pins | not run: the bench has no board with Ethernet that can be written |
| `ota` | `ota-esp32` | ESP32, ESP32-S3 | ESP32: `pass` |

The board results are from commit `16770fd` (0.30.0.5) of `ciot_c`, and the Windows and WSL results from `d6517bf`, the commit before it, which differs only in the ESP HTTP servers. The ESP8266 and `mqtt-publish-timeout` results are from the branch commit `867a5f4` (0.30.0.7), with the ESP8266 results from a D1 mini over UART. Bundles stay on the computer that ran them, so repeat the scenario to get the evidence. The ESP32 results are from a development kit over UART, and the ESP32-S3 results are from a board with only the native USB port connected, over HTTP. On that board, `uart-link`, `core-busy-wifi`, and `ota-esp32` cannot run, because they need UART 0. No instrument measured the pins. WSL is the only Linux host used so far.

The network of the bench matters. On a Wi-Fi network known to be unstable, `mqtt-reconfigure` failed in 2 of 19 runs on the ESP32: once the broker never saw the connection, and once the answer reached it 18 ms after the 5 s limit. A `core-read` on the ESP32-S3 also got no answer once there. On another network, with commit `2819f6e` (the same code), both boards passed `mqtt-reconfigure` in 20 of 20 runs, and `core-read` passed in 10 of 10 on the ESP32-S3. This points to the network, but does not prove it.

Update a row, and the [capability matrix](../capabilities.md) when it is affected, after a run on a new target or with a different result.

## Limits

- Only the testbench firmware of `ciot_c` can be deployed. A commit that does not contain it cannot be validated by a scenario.
- There is no nRF52 DFU scenario: nothing here delivers the update package. Use the [DFU workflow](nrf52-dfu.md).
- On ESP8266, `ciot_c` has no HTTP client, so `http-client` and `ota-esp32` do not cover it.
