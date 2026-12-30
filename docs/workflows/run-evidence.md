# Run Evidence

`tools/ciot_lab.py run` runs a built host program, and `tools/ciot_lab.py monitor` records the serial output of a board. Both stop after a bounded time and keep a bundle with what was seen.

```text
python tools/ciot_lab.py run --program tests --seconds 60 --expect "0 Failures"
python tools/ciot_lab.py monitor --device <id> --owner <owner> --seconds 30
```

| Option | Command | Meaning |
|---|---|---|
| `--program` | `run` | Name of a program in the build manifest |
| `--manifest` | `run` | Build manifest. The default is the last build of the whole repository for this host. |
| `--device` | `monitor` | Registered device ID. The port comes from its saved profile. |
| `--owner` | `monitor` | Lease owner of the calling session |
| `--profile` | `monitor` | Saved serial profile, `runtime` by default |
| `--seconds` | both | Maximum duration, 10 by default and 3600 at most |
| `--expect` | both | Regular expression that a line must match. Can be repeated. |

## Result

| `result` | Exit code | Meaning |
|---|---|---|
| `pass` | 0 | No fault was seen, and every expected line was |
| `blocked` | 5 | The program or port was not available, the device check refused the session, the connection was lost, or the board sent nothing |
| `fail` | 6 | A fault or boot loop was seen, an expected line is missing, or the program ended with an error |

A program that is still running at the end is stopped, which is not a failure. Its child processes are ended too, also when the program finished first. A fault seen before a lost connection is still a `fail`.

Reported faults are `panic`, `watchdog`, `brownout`, and `sanitizer`, each with the log lines around it. Three or more starts during one run are a boot loop, reported with the lines before the last three starts. Starts are recognized from the ESP boot ROM text, so a restarting nRF52 is not detected.

## Bundle

Each run has its own folder in `runs`, next to the local state file and outside Git. A run that was refused has one too, with the reason:

| File | Content |
|---|---|
| `summary.json` | The printed result: reasons, faults, times, and program source or device identity |
| `output.log` | Redacted output, limited to 5 MB. Later output is still searched for faults. Lines that arrive in pieces longer than 8 KB are searched but not written. |
| `messages.jsonl` | CIOT messages that the board sent on the same port, redacted |
| `build.json` | Copy of the build manifest, for host programs and for `flash` and `recover` |
| `work/` | Working directory of the host program |

The [flash](firmware-flash.md), [hardware control](hardware-control.md), and [scenario](scenarios.md) commands keep the same kind of bundle. The evidence levels are explained with the scenarios.

A monitor bundle does not tell which image is on the board. Files that a program writes to `work/` are not redacted.

## Notes

- `run` refuses a program whose SHA-256 differs from the manifest.
- `monitor` applies the same rules as `check-device` before it opens the port, and never uses another port.
- Opening the port can reset some boards, although both control lines are kept inactive.
- Without a terminal, C programs hold back their output. On Linux, `stdbuf` turns this off when it is installed. On Windows, the output arrives when the program ends or is stopped, and a crash can lose the last part of it.
