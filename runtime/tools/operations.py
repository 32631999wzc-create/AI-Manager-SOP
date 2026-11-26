"""Deterministic built-ins. Input paths are workspace-relative regular files."""
import difflib
import hashlib
import json
from pathlib import Path, PureWindowsPath

import yaml


class ToolFailure(Exception):
    def __init__(self, code, message, category="INPUT", retryable=False, diagnostics=None):
        super().__init__(message)
        self.code, self.category, self.retryable = code, category, retryable
        self.diagnostics = diagnostics


def workspace_path(root, relative):
    if not relative or Path(relative).is_absolute() or PureWindowsPath(relative).drive or relative.startswith(("\\", "/")):
        raise ToolFailure("PATH_DENIED", "Expected a workspace-relative path", "PERMISSION")
    root = Path(root).resolve(strict=True)
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ToolFailure("PATH_DENIED", "Path escapes workspace", "PERMISSION")
    return path


def read(arguments, root):
    path = workspace_path(root, arguments["path"])
    if not path.is_file():
        raise ToolFailure("FILE_MISSING", "Source file is missing")
    # Read through a bounded stream, including when a file grows after stat.
    with path.open("rb") as stream:
        data = stream.read(arguments.get("max_bytes", 32768) + 1)
    if len(data) > arguments.get("max_bytes", 32768):
        raise ToolFailure("INPUT_TOO_LARGE", "Source exceeds configured read size")
    return {"path": arguments["path"], "sha256": hashlib.sha256(data).hexdigest(), "text": data.decode("utf-8")}


def parse(arguments, root):
    source = read(arguments, root)
    suffix = Path(arguments["path"]).suffix.lower()
    if suffix == ".json":
        value = json.loads(source["text"])
    elif suffix in {".yaml", ".yml"}:
        value = yaml.safe_load(source["text"])
        # Reject timestamps and other non-JSON objects instead of coercing them.
        json.dumps(value, allow_nan=False)
    elif suffix in {".txt", ".md"}:
        value = source["text"]
    else:
        raise ToolFailure("FORMAT_UNSUPPORTED", "Supported: md, txt, json, yaml, yml")
    return {"path": source["path"], "sha256": source["sha256"], "value": value}


def search(arguments, root):
    matches = []
    # Explicit path list prevents uncontrolled traversal and broad eager loading.
    for relative in arguments["paths"]:
        source = read({"path": relative, "max_bytes": 32768}, root)
        for number, line in enumerate(source["text"].splitlines(), 1):
            if arguments["query"] in line:
                matches.append({"path": relative, "line": number, "text": line})
                if len(matches) >= arguments.get("max_matches", 20):
                    return {"matches": matches, "truncated": True}
    return {"matches": matches, "truncated": False}


def diff(arguments, root):
    before = read({"path": arguments["before"]}, root)
    after = read({"path": arguments["after"]}, root)
    return {"diff": "".join(difflib.unified_diff(before["text"].splitlines(True), after["text"].splitlines(True),
                                                fromfile=arguments["before"], tofile=arguments["after"]))}


def validate(arguments, root):
    from runtime.contracts import validate_payload
    return validate_payload(arguments["schema_id"], arguments["payload"])
