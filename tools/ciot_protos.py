"""Compare the generated protobuf files of ciot_c with the sources in ciot_protos.

The files are not generated again, because the C generator is not pinned. Their content is compared: the Python
files hold the whole description, and the C headers list every field and enum value.
"""
from __future__ import annotations

import ast
import io
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import Any

PROTOS = "ciot/proto/v2"
MESSAGE = re.compile(r"#define (\w+)_FIELDLIST\(X, a\)((?:.*\\\n)*.*)")
FIELD = re.compile(r"X\(a,\s*\w+,\s*\w+,\s*(\w+),\s*(\([^)]*\)|\w+),\s*(\d+)\)")
SERIALIZED = re.compile(r"AddSerializedFile\((b(['\"]).*?(?<!\\)\2)\)")
# nanopb names for types that are the same on the wire.
C_TYPES = {"UENUM": "ENUM", "FIXED_LENGTH_BYTES": "BYTES", "MSG_W_CB": "MESSAGE"}


class CompareError(Exception):
    """The files could not be compared, so nothing is known about them."""


def extract(repository: Path, commit: str, paths: list[str], folder: Path) -> None:
    """Write the files of a commit into a folder. The working tree can have local changes."""
    command = ["git", "-C", str(repository), "archive", "--format=tar", commit, "--", *paths]
    result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, check=False)
    if result.returncode:
        raise CompareError(f"{commit[:8]} of {repository.name} could not be read: {result.stderr.decode(errors='replace').strip()}")
    with tarfile.open(fileobj=io.BytesIO(result.stdout)) as archive:
        archive.extractall(folder, filter="data")


def describe(folder: Path) -> dict[str, Any]:
    """Return the description of every source file, as the protobuf compiler sees it."""
    from google.protobuf import descriptor_pb2

    files = sorted(path.relative_to(folder).as_posix() for path in (folder / PROTOS).glob("*.proto"))
    if not files:
        raise CompareError(f"no source file was found in {PROTOS}")
    output = folder / "description"
    result = subprocess.run(
        [
            sys.executable, "-c",
            "import sys, pathlib\nfrom grpc_tools import protoc\n"
            "extra = pathlib.Path(protoc.__file__).parent / '_proto'\n"
            "sys.exit(protoc.main(['protoc', f'-I{extra}', *sys.argv[1:]]))",
            f"-I{folder}", f"--descriptor_set_out={output}", *files,
        ],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", check=False,
    )
    if "No module named" in result.stderr:
        raise CompareError("Python package grpcio-tools is not installed")
    if result.returncode:
        raise CompareError(f"the sources do not compile: {result.stderr.strip()[-200:]}")
    found = {item.name: item for item in descriptor_pb2.FileDescriptorSet.FromString(output.read_bytes()).file}
    for item in found.values():
        clear_json_names(item.message_type)
    return found


def clear_json_names(messages: Any) -> None:
    """The compiler writes these names, but not into the generated files."""
    for message in messages:
        for part in (*message.field, *message.extension):
            part.ClearField("json_name")
        clear_json_names(message.nested_type)


def python_differs(path: Path, source: Any) -> bool:
    match = SERIALIZED.search(path.read_text(encoding="utf-8"))
    if not match:
        raise CompareError(f"{path.name} has no description")
    return type(source).FromString(ast.literal_eval(match.group(1))) != source


def c_name(name: str) -> str:
    return "CIOT_" + re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name).upper()


def c_differences(path: Path, source: Any) -> list[str]:
    text = path.read_text(encoding="utf-8")
    lists = {match.group(1): FIELD.findall(match.group(2)) for match in MESSAGE.finditer(text)}
    kinds = source.DESCRIPTOR.file.message_types_by_name["FieldDescriptorProto"].enum_types_by_name["Type"].values_by_number
    found = []
    for message in source.message_type:
        if c_name(message.name) not in lists:
            found.append(f"{message.name} is missing")
            continue
        # A member of a oneof is written as (oneof,name,path).
        actual = {
            (int(number), C_TYPES.get(kind, kind), name.strip("()").split(",")[1 if "," in name else 0])
            for kind, name, number in lists[c_name(message.name)]
        }
        if actual != {(field.number, kinds[field.type].name[len("TYPE_"):], field.name) for field in message.field}:
            found.append(f"{message.name} has other fields")
    for extra in sorted(set(lists) - {c_name(message.name) for message in source.message_type}):
        found.append(f"{extra} is not in the source")
    for enum in source.enum_type:
        if not all(re.search(rf"\bCIOT_{value.name}\s*=\s*{value.number}\b", text) for value in enum.value):
            found.append(f"{enum.name} has other values")
    return found


def compare(ciot_c: Path, commit: str, protos: Path, protos_commit: str) -> list[str]:
    """Return every difference between the generated files of one commit and the sources of the other."""
    differences = []
    with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
        generated, sources = Path(first), Path(second)
        extract(protos, protos_commit, [PROTOS], sources)
        extract(ciot_c, commit, [f"src/protos/{PROTOS}", f"scripts/{PROTOS}"], generated)
        described = describe(sources)
        names = {name[: -len(".proto")] for name in described}
        for suffix, root in ((".pb.h", generated / "src" / "protos"), ("_pb2.py", generated / "scripts")):
            files = {path.relative_to(root).as_posix()[: -len(suffix)]: path for path in (root / PROTOS).glob(f"*{suffix}")}
            if not files:
                raise CompareError(f"no generated {suffix} file was found")
            # A source that ciot_c does not use needs no generated file.
            differences += [f"{Path(name).name}{suffix} has no source" for name in sorted(set(files) - names)]
            for name in sorted(set(files) & names):
                source = described[f"{name}.proto"]
                if suffix == ".pb.h":
                    differences += [f"{Path(name).name}{suffix}: {text}" for text in c_differences(files[name], source)]
                elif python_differs(files[name], source):
                    differences.append(f"{Path(name).name}{suffix} differs from its source")
    return differences
