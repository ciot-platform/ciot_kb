---
name: ciot-device-http
description: "Interact with CIOT HTTP client or server interfaces. Use for URL, route, status, config, request, response, timeout, and connectivity work over HTTP."
argument-hint: "target=windows|linux|wsl|esp32 role=client|server operation=<task>"
---

# CIOT Device HTTP

## Procedure

1. Confirm target backend and feature availability in the capability matrix.
2. Inspect the current HTTP client/server protobuf and header for the selected operation.
3. Obtain URL/route/port from explicit task input or current CIOT config. Never assume localhost means the embedded device.
4. Verify DNS/TCP/TLS reachability separately from CIOT semantics. To test the client or its error handling, start an `http` network fixture instead of using a public server.
5. Construct the smallest supported request with explicit method, timeout, body metadata, and headers only where the selected backend supports them.
6. Wait for a terminal result and distinguish HTTP status, transport failure, timeout, and incomplete/truncated data.
7. Redact credentials and query tokens in output.
8. Record backend limitations; do not claim portable behavior fixed by upstream issue `#109` until verified.

## References

- [HTTP interface](../../../docs/interfaces/http.md)
- [Network fixtures](../../../docs/workflows/network-fixtures.md)
- [Capability matrix](../../../docs/capabilities.md)
- <https://github.com/ciot-platform/ciot_c/issues/109>
