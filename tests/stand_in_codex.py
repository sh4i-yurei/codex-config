#!/usr/bin/env python3
"""A stand-in for `codex app-server` that answers hooks/list the way codex-cli 0.178.0 does.

FAKE_CODEX picks a fault: error, silent, exit, fewer, warning, errors, linger (answers, then doesn't exit)
or orphan (answers and exits, leaving a child), no-lists (leaves out warnings and errors), deaf (stops reading
after initialize) or foreign (also lists a hook from another file). Unset, it answers properly.
FAKE_CODEX_APPEND, a JSON pair of a file and a text, adds the text to the file while it answers.
FAKE_CODEX_LOG names a file that gets one line per start. Beside it, `.asked` gets the folders of each
hooks/list, and `.child` the process id of the child that a silent run starts, as real Codex starts git.
Like the real one, it drops an answer still owed when its input closes, and sends a message with no id.
"""

import hashlib
import json
import os
import re
import select
import subprocess
import sys
import time
from pathlib import Path

import tomllib

fault = os.environ.get("FAKE_CODEX", "")


def note(ending, text):
    if os.environ.get("FAKE_CODEX_LOG"):
        with open(os.environ["FAKE_CODEX_LOG"] + ending, "a") as log:
            log.write(text + "\n")


def snake(name):
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def trust(event, matcher, hook):
    text = json.dumps([event, matcher, hook], sort_keys=True)
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def listing(home):
    path = home / "hooks.json"
    config = home / "config.toml"
    state = (
        tomllib.loads(config.read_text()).get("hooks", {}).get("state", {})
        if config.exists()
        else {}
    )
    try:
        events = json.loads(path.read_text())["hooks"] if path.exists() else {}
    except ValueError as error:
        return [], [f"failed to parse hooks config {path}: {error}"]
    found = []
    for event, groups in events.items():
        for g, group in enumerate(groups):
            for h, hook in enumerate(group["hooks"]):
                key = f"{path}:{snake(event)}:{g}:{h}"
                digest = trust(event, group.get("matcher"), hook)
                old = state.get(key, {}).get("trusted_hash")
                status = (
                    "untrusted"
                    if old is None
                    else "trusted"
                    if old == digest
                    else "modified"
                )
                found.append(
                    {
                        "key": key,
                        "eventName": event[0].lower() + event[1:],
                        "handlerType": "command",
                        "command": hook.get("command"),
                        "matcher": group.get("matcher"),
                        "timeoutSec": hook.get("timeout"),
                        "sourcePath": str(path),
                        "source": "user",
                        "enabled": True,
                        "currentHash": digest,
                        "trustStatus": status,
                    }
                )
    return found, []


def lines():
    data = b""
    while chunk := os.read(0, 65536):
        data += chunk
        while b"\n" in data:
            line, data = data.split(b"\n", 1)
            yield line


def serve():
    home = Path(os.environ.get("CODEX_HOME") or Path(os.environ["HOME"]) / ".codex")
    note("", str(home))
    if sys.argv[1:] != ["app-server"]:
        sys.exit(f"unexpected arguments: {sys.argv[1:]}")

    for line in lines():
        message = json.loads(line)
        if message.get("method") == "initialize":
            client = message.get("params", {}).get("clientInfo", {})
            if not isinstance(client, dict) or not all(
                isinstance(client.get(key), str) for key in ("name", "version")
            ):
                print(
                    json.dumps(
                        {
                            "id": message["id"],
                            "error": {"message": "invalid initialize"},
                        }
                    ),
                    flush=True,
                )
                continue
            if fault == "exit":
                sys.exit(3)
            if fault == "deaf":
                os.close(0)
            print(json.dumps({"id": message["id"], "result": {}}), flush=True)
            print(
                json.dumps({"method": "remoteControl/status/changed", "params": {}}),
                flush=True,
            )
            if fault == "deaf":
                time.sleep(600)
        if message.get("method") == "hooks/list":
            note(
                ".asked",
                json.dumps(
                    {
                        "cwd": os.getcwd(),
                        "cwds": message["params"]["cwds"],
                        "HOME": os.environ.get("HOME"),
                    }
                ),
            )
            if fault in ("silent", "linger", "orphan"):
                child = subprocess.Popen(
                    ["sleep", "600"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                )
                note(".child", str(child.pid))
            if fault == "silent":
                time.sleep(600)
            if select.select([0], [], [], 0.05)[
                0
            ]:  # nothing more is sent, so readable means closed
                sys.exit(0)
            hooks, warnings = listing(home)
            if fault == "foreign":
                hooks.append({"key": "plugin:stop:0:0", "sourcePath": "plugin"})
            if fault == "fewer":
                hooks = hooks[1:]
            if fault == "warning":
                warnings = ["one hook was skipped"]
            answer = {
                "result": {
                    "data": [
                        {
                            "cwd": message["params"]["cwds"][0],
                            "hooks": hooks,
                            "warnings": warnings,
                            "errors": [],
                        }
                    ]
                }
            }
            if fault == "no-lists":
                del answer["result"]["data"][0]["warnings"]
                del answer["result"]["data"][0]["errors"]
            if fault == "errors":
                answer["result"]["data"][0]["errors"] = [
                    {"path": "x", "message": "one hook\nfailed to load"}
                ]
            if os.environ.get("FAKE_CODEX_APPEND"):
                target, text = json.loads(os.environ["FAKE_CODEX_APPEND"])
                with open(target, "a") as handle:
                    handle.write(text)
            if fault == "error":
                answer = {"error": {"code": -32603, "message": "the list failed"}}
            if fault == "opaque-error":
                answer = {"error": {"code": -32603}}
            if fault == "stderr":
                print("app-server diagnostic", file=sys.stderr, flush=True)
            if fault == "malformed":
                print("not JSON", flush=True)
                continue
            print(json.dumps({"id": message["id"], **answer}), flush=True)
            if fault == "linger":
                time.sleep(600)


if __name__ == "__main__":
    serve()
