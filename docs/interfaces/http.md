# HTTP Interfaces

## Purpose

CIOT provides HTTP client and HTTP server interfaces. Use them at the transport level: CIOT KB workflows describe configuration, request/response handling, and CIOT message routing, not application-specific endpoint schemas.

## Source index

- client public API: [`include/ciot_http_client.h`](https://github.com/ciot-platform/ciot_c/blob/develop/include/ciot_http_client.h)
- server public API: [`include/ciot_http_server.h`](https://github.com/ciot-platform/ciot_c/blob/develop/include/ciot_http_server.h)
- client protocol: [`ciot/proto/v2/http_client.proto`](https://github.com/ciot-platform/ciot_protos/blob/main/ciot/proto/v2/http_client.proto)
- server protocol: [`ciot/proto/v2/http_server.proto`](https://github.com/ciot-platform/ciot_protos/blob/main/ciot/proto/v2/http_server.proto)
- Mongoose implementations: [`src/mg/`](https://github.com/ciot-platform/ciot_c/tree/develop/src/mg)
- ESP32 implementations: [`src/esp32/`](https://github.com/ciot-platform/ciot_c/tree/develop/src/esp32)

## Interaction workflow

For a client request:

1. Resolve the current URL, method, timeout, headers, and body from the task or current interface config.
2. Apply only values supported by the selected backend.
3. Send through the CIOT request mechanism.
4. Wait for a terminal response/event.
5. Distinguish HTTP status, transport error, timeout, and incomplete/truncated response.

For a server interaction:

1. Obtain the configured address, route, and port from current config.
2. Verify network reachability outside CIOT first.
3. Send the CIOT message in the format expected by the route.
4. Correlate the HTTP response to the pending CIOT request.

## Current limitation

HTTP-client behavior differs across the backends in the repository and is tracked by the upstream issue <https://github.com/ciot-platform/ciot_c/issues/109>. Do not claim portable custom headers, large request/response bodies, or truncation behavior until the selected backend demonstrates it.
