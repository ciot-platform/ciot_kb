# Network Fixtures

`tools/ciot_lab.py fixture` starts HTTP and MQTT peers on this host, so that a test does not depend on public servers and can cause network failures on purpose. Each fixture is a background process that ends by itself after a set time.

```text
python tools/ciot_lab.py fixture start mqtt --owner <owner> --bind <address>
python tools/ciot_lab.py fixture start http --owner <owner> --bind <address> --file <image>
python tools/ciot_lab.py fixture status
python tools/ciot_lab.py fixture set --id <id> --owner <owner> --fault status=503 --fault count=2
python tools/ciot_lab.py fixture set --id <id> --owner <owner> --pause
python tools/ciot_lab.py fixture stop --id <id> --owner <owner>
```

`start` prints the ID, the URL, and the URL of each served file. `--port 0`, the default, selects a free port. `--seconds` sets the lifetime: 1800 by default and 3600 at most.

## Network interface

A fixture listens on one IPv4 address, `127.0.0.1` by default. That is enough for host programs. For a board, pass the address of this host on the test network; the host firewall must allow the connection. Listening on all addresses is refused.

## HTTP

A request to `/files/<name>` returns a file given with `--file`, for example an OTA image. The content is read at the start, so a later build does not change it. Any other path returns the request body, or `ok` when there is none.

| Fault | Effect |
|---|---|
| `delay=<seconds>` | Waits before the answer |
| `status=<code>` | Changes the status code |
| `truncate` | Announces the full length, sends half of it, and closes |
| `drop` | Closes without an answer |
| `count=<n>` | Ends the other faults after `n` requests |

There is no TLS, so HTTPS and certificate checks are not covered.

## MQTT

The broker supports MQTT 3.1.1 with QoS 0 and 1, retained messages, wildcards, last will, and keep-alive. It accepts QoS 2 messages and delivers them with QoS 1. It keeps no session after a disconnect, and does not send unacknowledged messages again. It is a test peer, not a reference: use a full broker, saved as an endpoint, for conformance or persistent sessions.

`--pause` closes the port and all connections, and `--resume` opens the same port again: use them for reconnection tests.

| Fault | Effect |
|---|---|
| `mute` | Stays connected but sends nothing: no answers, no messages, and no CONNACK to new clients |
| `hold` | Does not close the connection of a client that said goodbye, until the fault ends or the broker pauses |
| `stall=<client id>` | Stops reading from this client. After a few kilobytes its writes block. |

The `disconnect` event tells in `closed_by` whether the `client` or the `broker` closed the connection first.

To require a login, set `CIOT_TEST_MQTT_USERNAME` and `CIOT_TEST_MQTT_PASSWORD` before `start`. They are not written to any file.

## Result

| Exit code | Meaning |
|---|---|
| 0 | Done. A paused fixture is not an error. |
| 5 | Refused: the port is in use, the fixture belongs to another owner, or it is not running |
| 6 | A fixture does not answer. `lost` means that its process is gone. |

Only the owner can change or stop a fixture. Stopping goes through a local control port with a random token, never through a process ID, so no other program can be hit.

`events_file` lists the requests or MQTT packets that arrived. Bodies and payloads appear only as size and SHA-256.

## Test Wi-Fi

The test network is read from the untracked `wifi_settings.local.h` of `ciot_c`. `resources` reports with `wifi_settings_file` whether it holds a network, never which one.
