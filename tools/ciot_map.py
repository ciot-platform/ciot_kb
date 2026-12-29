#!/usr/bin/env python3
"""Create a redacted, read-only CIOT interface map over UART."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ciot_client import CiotClient, ClientError, RequestTimeout, UartTransport, load_protocol  # noqa: E402


def probe(client: CiotClient, iface_id: int, iface_type: int, data_type: int) -> dict[str, Any]:
    try:
        response = client.get_data(iface_id, iface_type, data_type)
    except RequestTimeout as error:
        return {"supported": False, "error": "timeout", "logs": error.logs}
    except ClientError as error:
        return {"supported": False, "error": f"{error.kind}: {error}", "logs": error.logs}
    return {
        "supported": response.ok,
        "error": response.error_name,
        "response": client.redactor.message(response.message),
        "logs": response.logs,
    }


def main() -> int:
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

    protocol = load_protocol(args.python_protos_root)
    DataType, IfaceType = protocol.DataType, protocol.IfaceType
    operations = {"info": DataType.DATA_TYPE_INFO, "status": DataType.DATA_TYPE_STATUS, "config": DataType.DATA_TYPE_CONFIG}
    result: dict[str, Any] = {"transport": {"kind": "uart", "port": args.port, "baud": args.baud}, "interfaces": []}

    transport = UartTransport(args.port, args.baud, dtr=args.dtr, rts=args.rts)
    with CiotClient(transport, protocol, args.timeout) as client:
        root = probe(client, 0, IfaceType.IFACE_TYPE_CIOT, operations["info"])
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
                entry[name] = probe(client, iface_id, iface_type, data_type)
            result["interfaces"].append(entry)

    output = json.dumps(result, indent=2, sort_keys=True)
    print(output)
    if args.output:
        Path(args.output).write_text(output + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
