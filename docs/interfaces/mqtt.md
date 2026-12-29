# MQTT Client Interface

## Purpose

The MQTT client interface connects to a broker, publishes messages, subscribes to topics, and emits connection/message/error events. Broker credentials and application topic policy do not belong in this KB.

## Source index

- public API: [`include/ciot_mqtt_client.h`](https://github.com/ciot-platform/ciot_c/blob/develop/include/ciot_mqtt_client.h)
- protocol: [`ciot/proto/v2/mqtt_client.proto`](https://github.com/ciot-platform/ciot_protos/blob/main/ciot/proto/v2/mqtt_client.proto)
- common base: [`src/common/ciot_mqtt_client_base.c`](https://github.com/ciot-platform/ciot_c/blob/develop/src/common/ciot_mqtt_client_base.c)
- Mongoose backend: [`src/mg/ciot_mqtt_client.c`](https://github.com/ciot-platform/ciot_c/blob/develop/src/mg/ciot_mqtt_client.c)
- ESP32 backend: [`src/esp32/ciot_mqtt_client.c`](https://github.com/ciot-platform/ciot_c/blob/develop/src/esp32/ciot_mqtt_client.c)

## Interaction workflow

1. Load the target's current MQTT config through CIOT Core.
2. Keep secrets out of logs and KB examples; inject them only in the local runtime environment.
3. Confirm broker DNS/TCP/TLS reachability.
4. Start or apply the interface config.
5. Observe connection status and events.
6. Publish/subscribe with explicit topic, QoS, retain setting, and timeout for the task.
7. Correlate received CIOT messages and responses before applying application behavior.

## Support boundary

The nRF52 PCA10040 reference config disables the MQTT client. Windows/Linux and ESP32 depend on the enabled backend and current feature configuration.

The publish request of the API is rejected by the common base on every target. CIOT requests that arrive over MQTT are answered. On Windows, the Mongoose backend does not connect again by itself after the broker was gone.
