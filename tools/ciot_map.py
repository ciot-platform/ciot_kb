#!/usr/bin/env python3
"""Create a redacted, read-only CIOT interface map over UART."""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    import serial


def add_proto_path(path: str) -> None:
    root = Path(path).expanduser().resolve()
    if not root.exists():
        raise ValueError(f"Python protobuf root does not exist: {root}")
    sys.path.insert(0, str(root))


def imports():
    from ciot.proto.v2.iface_pb2 import DataType, GetData, IfaceInfo, IfaceType  # type: ignore[import-not-found]
    from ciot.proto.v2.msg_data_pb2 import MsgData  # type: ignore[import-not-found]
    from ciot.proto.v2.msg_pb2 import Msg, MsgType  # type: ignore[import-not-found]

    return DataType, GetData, IfaceInfo, IfaceType, MsgData, Msg, MsgType


def frame(payload: bytes) -> bytes:
    return b"{" + len(payload).to_bytes(2, "little") + payload + b"}"


def send_request(uart: serial.Serial, request, timeout: float):
    uart.reset_input_buffer()
    uart.write(frame(request.SerializeToString()))
    deadline = time.monotonic() + timeout
    raw = bytearray()
    logs = bytearray()
    in_frame = False
    expected = -1
    while time.monotonic() < deadline:
        data = uart.read(1024)
        if not data:
            continue
        for byte in data:
            if not in_frame:
                if byte == ord("{"):
                    in_frame = True
                    raw.clear()
                    expected = -1
                else:
                    logs.append(byte)
                continue
            raw.append(byte)
            if len(raw) == 2:
                expected = int.from_bytes(raw, "little")
            elif expected >= 0 and len(raw) >= expected + 3 and byte == ord("}"):
                return bytes(raw[2:-1]), logs.decode("utf-8", errors="replace")
    return None, logs.decode("utf-8", errors="replace")


def redact(name: str, value: Any) -> Any:
    if isinstance(value, dict):
        return {key: redact(key, item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(name, item) for item in value]
    lowered = name.lower()
    if any(secret in lowered for secret in ("password", "passwd", "token", "secret", "key", "credential", "cookie")):
        return "<redacted>"
    return value


def message_dict(message) -> dict[str, Any]:
    from google.protobuf.json_format import MessageToDict  # type: ignore[import-not-found]

    return redact("", MessageToDict(message, preserving_proto_field_name=True))


def probe(uart: serial.Serial, Msg, MsgData, GetData, IfaceInfo, msg_id: int, iface_id: int, iface_type: int, data_type: int, timeout: float):
    request = Msg(
        id=msg_id,
        iface=IfaceInfo(id=iface_id, type=iface_type),
        data=MsgData(get_data=GetData(type=data_type)),
    )
    payload, logs = send_request(uart, request, timeout)
    if payload is None:
        return {"supported": False, "error": "timeout", "logs": logs}
    response = Msg()
    try:
        response.ParseFromString(payload)
    except Exception as error:
        return {"supported": False, "error": f"decode: {error}", "logs": logs}
    return {
        "supported": int(response.error) == 0,
        "error": response.DESCRIPTOR.fields_by_name["error"].enum_type.values_by_number[int(response.error)].name,
        "response": message_dict(response),
        "logs": logs,
    }


def main() -> int:
    import serial

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", required=True)
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--timeout", type=float, default=3.0)
    parser.add_argument("--python-protos-root", required=True)
    parser.add_argument("--dtr", action="store_true")
    parser.add_argument("--rts", action="store_true")
    parser.add_argument("--max-ifaces", type=int, default=64)
    parser.add_argument("--output")
    args = parser.parse_args()

    add_proto_path(args.python_protos_root)
    DataType, GetData, IfaceInfo, IfaceType, MsgData, Msg, _ = imports()
    operations = {"info": DataType.DATA_TYPE_INFO, "status": DataType.DATA_TYPE_STATUS, "config": DataType.DATA_TYPE_CONFIG}
    result: dict[str, Any] = {"transport": {"kind": "uart", "port": args.port, "baud": args.baud}, "interfaces": []}

    with serial.Serial(args.port, args.baud, timeout=0.1) as uart:
        uart.dtr = args.dtr
        uart.rts = args.rts
        root_id = 1
        root = probe(uart, Msg, MsgData, GetData, IfaceInfo, root_id, 0, IfaceType.IFACE_TYPE_CIOT, operations["info"], args.timeout)
        result["core"] = root
        if not root.get("supported"):
            output = json.dumps(result, indent=2, sort_keys=True)
            print(output)
            if args.output:
                Path(args.output).write_text(output + "\n", encoding="utf-8")
            return 2

        raw_ifaces = root["response"].get("data", {}).get("ciot", {}).get("info", {}).get("ifaces", [])
        iface_types = [int(item) if str(item).isdigit() else IfaceType.Value(item) for item in raw_ifaces]
        for iface_id, iface_type in enumerate(iface_types[: args.max_ifaces]):
            entry: dict[str, Any] = {
                "id": iface_id,
                "type": iface_type,
                "type_name": IfaceType.Name(iface_type),
            }
            if iface_type == IfaceType.IFACE_TYPE_UNDEFINED:
                for name in operations:
                    entry[name] = {"supported": False, "error": "undefined-slot", "skipped": True}
                result["interfaces"].append(entry)
                continue
            if iface_type == IfaceType.IFACE_TYPE_SOCKET:
                entry["note"] = "generic transport without interface-specific protobuf config/status"
            for name, data_type in operations.items():
                root_id += 1
                entry[name] = probe(uart, Msg, MsgData, GetData, IfaceInfo, root_id, iface_id, iface_type, data_type, args.timeout)
            result["interfaces"].append(entry)

    output = json.dumps(result, indent=2, sort_keys=True)
    print(output)
    if args.output:
        Path(args.output).write_text(output + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
