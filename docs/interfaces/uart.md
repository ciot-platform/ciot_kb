# UART Interface

## Purpose

UART transports CIOT messages using the configured framing/decoder stack. It is available as a platform interface and is also used by host tooling to communicate with embedded devices.

## Source index

- public interface: [`include/ciot_uart.h`](https://github.com/ciot-platform/ciot_c/blob/develop/include/ciot_uart.h)
- protocol definition: [`ciot/proto/v2/uart.proto`](https://github.com/ciot-platform/ciot_protos/blob/main/ciot/proto/v2/uart.proto)
- common base: [`src/common/ciot_uart_base.c`](https://github.com/ciot-platform/ciot_c/blob/develop/src/common/ciot_uart_base.c)
- implementations: [`src/esp32/ciot_uart.c`](https://github.com/ciot-platform/ciot_c/blob/develop/src/esp32/ciot_uart.c), [`src/nrf/ciot_uart.c`](https://github.com/ciot-platform/ciot_c/blob/develop/src/nrf/ciot_uart.c), [`src/win/ciot_uart.c`](https://github.com/ciot-platform/ciot_c/blob/develop/src/win/ciot_uart.c)
- stubs without a working driver: [`src/linux/ciot_uart.c`](https://github.com/ciot-platform/ciot_c/blob/develop/src/linux/ciot_uart.c), [`src/esp8266/ciot_uart.c`](https://github.com/ciot-platform/ciot_c/blob/develop/src/esp8266/ciot_uart.c)

## Operational workflow

1. Resolve the saved port profile; never use a fixed or fallback port.
2. Confirm no flash tool or monitor owns the port.
3. Open the UART interface with the selected config and expected framing.
4. Send a CIOT request and wait for its correlated response/event.
5. Read status on failure before retrying.
6. Close the resource cleanly.

## Config and status

Use the current `.proto` and header for exact fields. The workflow supports get config, apply config, save config, and get status through the Core/interface contract. Do not infer support for `available()` on nRF52; its public header marks the operation unsupported there.

## Common failures

- saved port does not exist;
- port is busy because monitor or programming owns it;
- baud/framing mismatch;
- incomplete or oversized frame;
- target stopped or decoder reset on UART error;
- request timeout while the Core is still busy.
