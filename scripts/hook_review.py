"""Install hooks.json as a real file, after a yes for every hook nobody has approved."""

import copy
import json
import os
import re
import select
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path

import tomllib

TIMEOUT = 30
QUESTION = "Install these hooks? Type yes to approve them: "
RELAY = re.compile(
    r'node "[^"]*/assets/plugins/openrig-core/hooks/scripts/activity-relay\.cjs"'
)


class Refused(Exception):
    """A reason to leave the home folder as it is."""


def backup_path(path):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    return path.with_name(f"{path.name}.bak-{stamp}")


def backup(path):
    """Move a file or link aside under a dated name."""
    target = backup_path(path)
    path.rename(target)
    print(f"Backup: {target}")


def one_line(text):
    return " ".join(str(text).split())


def unreadable(path, error):
    return Refused(f"can't read {path}: {one_line(error)}")


def parse_hooks(path, content):
    try:
        data = json.loads(content)
    except ValueError as error:
        raise unreadable(path, error) from None
    events = data.get("hooks", {}) if isinstance(data, dict) else None
    if not isinstance(events, dict) or not all(
        isinstance(groups, list)
        and all(
            isinstance(group, dict)
            and isinstance(group.get("hooks"), list)
            and all(isinstance(handler, dict) for handler in group["hooks"])
            for group in groups
        )
        for groups in events.values()
    ):
        raise unreadable(path, "not a Codex hooks file")
    return data


def snapshot(path):
    """What is at a path: where its link leads, and the bytes it holds."""
    try:
        link = os.readlink(path) if path.is_symlink() else None
        return link, path.read_bytes() if path.exists() else None
    except OSError as error:
        raise unreadable(path, error) from None


def read_config(path):
    """The text and parsed contents of the machine's config.toml."""
    if path.is_symlink():
        raise Refused(f"refusing to edit the symlinked {path}")
    try:
        text = path.read_bytes().decode() if path.exists() else ""
        return text, tomllib.loads(text)
    except (OSError, ValueError) as error:
        raise unreadable(path, error) from None


def is_openrig(group):
    """Whether OpenRig 0.8.3 would take a group for its own."""
    if set(group) != {"hooks"} or len(group["hooks"]) != 1:
        return False
    handler = group["hooks"][0]
    return (
        set(handler) == {"type", "command", "timeout", "statusMessage"}
        and handler["type"] == "command"
        and handler["timeout"] == 5
        and handler["statusMessage"] == "OpenRig activity"
        and RELAY.fullmatch(str(handler["command"])) is not None
    )


def installable(repository, installed):
    """The repository's hooks, with the OpenRig groups the installed file has."""
    events = {
        event: [group for group in groups if not is_openrig(group)]
        for event, groups in repository.get("hooks", {}).items()
    }
    for event, groups in installed.get("hooks", {}).items():
        own = [group for group in groups if is_openrig(group)]
        if own:
            events.setdefault(event, []).append(own[0])
    kept = {event: groups for event, groups in events.items() if groups}
    return {**repository, "hooks": kept}


def handlers(data):
    """Each hook's event, place in the trust key and handler with its matcher."""
    for event, groups in data.get("hooks", {}).items():
        name = re.sub(r"(?<!^)(?=[A-Z])", "_", event).lower()
        for g, group in enumerate(groups):
            matcher = {"matcher": group["matcher"]} if "matcher" in group else {}
            for h, handler in enumerate(group["hooks"]):
                yield event, f"{name}:{g}:{h}", {**matcher, **handler}


def removed(installed, new):
    """The groups of the installed file that the new one lacks."""
    for event, groups in installed.get("hooks", {}).items():
        remaining = list(new["hooks"].get(event, []))
        for group in groups:
            if group in remaining:
                remaining.remove(group)
            else:
                yield event, group


def with_hashes(text, hashes):
    """A config.toml text with these trusted hashes set and nothing else changed.

    Raises ValueError when the text can't be edited that way.
    """
    old = tomllib.loads(text)
    expected = copy.deepcopy(old)
    lines = text.split("\n")
    for key, value in hashes.items():
        state = expected.setdefault("hooks", {}).setdefault("state", {})
        entry = state.setdefault(key, {})
        if entry.get("trusted_hash") == value:
            continue
        entry["trusted_hash"] = value
        set_hash(lines, key, value)
    if expected == old:
        return text
    new = "\n".join(lines)
    if tomllib.loads(new) != expected:
        raise ValueError("the edit would change something else")
    return new


def parsed_line(line):
    try:
        return tomllib.loads(line)
    except ValueError:
        return None


def table_name(line):
    """The table a header line opens, or None for any other line."""
    node = parsed_line(line) if line.lstrip().startswith("[") else None
    if node is None:
        return None
    names = []
    while isinstance(node, dict) and node:
        name, node = next(iter(node.items()))
        names.append(name)
    return tuple(names)


def set_hash(lines, key, value):
    """Write one trusted_hash into its table, adding the table if there is none."""
    assignment = f"trusted_hash = {json.dumps(value)}"
    inside = False
    header = None
    for index, line in enumerate(lines):
        name = table_name(line)
        if name is not None:
            inside = name == ("hooks", "state", key)
            if inside:
                header = index
        elif inside and "trusted_hash" in (parsed_line(line) or {}):
            lines[index] = assignment
            return
    if header is not None:
        lines.insert(header + 1, assignment)
        return
    table = f"[hooks.state.{json.dumps(key, ensure_ascii=False)}]"
    if lines[-1]:
        lines.append("")
    lines.extend([table, assignment, ""])


def send(process, message):
    try:
        process.stdin.write(json.dumps(message).encode() + b"\n")
    except BrokenPipeError:
        raise Refused("Codex couldn't check the hooks: codex app-server exited early")


def messages(process, deadline):
    """The JSON messages codex prints, until the deadline."""
    output = process.stdout.fileno()
    pending = b""
    while True:
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([output], [], [], left)[0]:
            raise Refused(
                f"Codex couldn't check the hooks: no answer within {TIMEOUT} seconds"
            )
        chunk = os.read(output, 65536)
        if not chunk:
            raise Refused(
                "Codex couldn't check the hooks: codex app-server exited early"
            )
        *complete, pending = (pending + chunk).split(b"\n")
        for line in complete:
            try:
                yield json.loads(line)
            except ValueError:  # includes bytes that aren't UTF-8
                raise Refused(
                    "Codex couldn't check the hooks: invalid response from codex app-server"
                ) from None


def failure(reported):
    """Codex's own words for an error or warning."""
    if isinstance(reported, dict):
        reported = reported.get("message", reported)
    return Refused(f"Codex couldn't check the hooks: {one_line(reported)}")


def answer(received, number):
    for message in received:
        if message.get("id") == number:
            if "error" in message:
                raise failure(message["error"])
            return message["result"]


def exchange(program, folder):
    """Ask a codex app-server, in a session of its own, for the hooks it sees."""
    deadline = time.monotonic() + TIMEOUT
    try:
        process = subprocess.Popen(
            [program, "app-server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
            cwd=folder,
            env={**os.environ, "CODEX_HOME": str(folder), "HOME": str(folder)},
            start_new_session=True,
        )
    except OSError as error:
        raise failure(error) from None
    try:
        received = messages(process, deadline)
        client = {"name": "codex-config-setup", "version": "1"}
        send(
            process,
            {"id": 1, "method": "initialize", "params": {"clientInfo": client}},
        )
        answer(received, 1)
        send(process, {"method": "initialized"})
        send(
            process,
            {"id": 2, "method": "hooks/list", "params": {"cwds": [str(folder)]}},
        )
        result = answer(received, 2)
        # Codex drops an answer it still owes once its input closes.
        process.stdin.close()
        with suppress(subprocess.TimeoutExpired):
            process.wait(max(0, deadline - time.monotonic()))
        return result
    finally:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        process.stdin.close()
        process.stdout.close()


def ask_codex(new, trusted):
    """What Codex makes of the new hooks in an empty home, by place in the trust key."""
    program = shutil.which("codex")
    if program is None:
        raise Refused("Codex couldn't check the hooks: codex isn't on PATH")
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary).resolve()
        hooks = folder / "hooks.json"
        hooks.write_text(json.dumps(new, indent=2) + "\n")
        entries = {f"{hooks}:{place}": value for place, value in trusted.items()}
        config = with_hashes("[features]\nhooks = true\n", entries)
        (folder / "config.toml").write_text(config)
        result = exchange(os.path.abspath(program), folder)
    listed = {}
    for data in result["data"]:
        for reported in [*data.get("errors", []), *data.get("warnings", [])]:
            raise failure(reported)
        for hook in data["hooks"]:
            if hook["sourcePath"] == str(hooks):
                listed[hook["key"].removeprefix(f"{hooks}:")] = hook
    return listed


def recorded(config, hooks):
    """The hashes config.toml trusts for a hooks file, by place in the trust key."""
    prefix = f"{hooks}:"
    return {
        key.removeprefix(prefix): entry["trusted_hash"]
        for key, entry in config.get("hooks", {}).get("state", {}).items()
        if key.startswith(prefix) and "trusted_hash" in entry
    }


def scripts(command, home):
    """The files a command names."""
    try:
        words = shlex.split(command)
    except ValueError:
        return []
    paths = [home / word[2:] if word.startswith("~/") else Path(word) for word in words]
    # A relative word names no particular file: hooks run in each session's folder.
    return [path for path in paths if path.is_absolute() and os.path.isfile(path)]


def show(pending, old, new, home):
    """Print each hook that needs a yes."""
    before = {place: handler for _, place, handler in handlers(old)}
    for number, (event, place, handler, status) in enumerate(pending, 1):
        label = "changed" if status == "modified" else "new"
        was = before.get(place)
        if was in [other for name, _, other in handlers(new) if name == event]:
            # Still in the file: a hook was put in front of it, or it didn't change.
            if was != handler:
                label = "new"
            was = None
        print(f"{number}. {event}: {label}")
        print(f"   now: {json.dumps(handler)}")
        if was is not None:
            print(f"   was: {json.dumps(was)}")
        for path in scripts(handler.get("command", ""), home):
            print(f"   script: {json.dumps(str(path))[1:-1]}")


def approved():
    try:
        return input(QUESTION) == "yes"
    except EOFError:
        return False


def write(path, content):
    """Replace a path with a real file, keeping the mode of the file it was."""
    was_file = path.is_file() and not path.is_symlink()
    mode = path.stat().st_mode & 0o777 if was_file else 0o600
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=f"{path.name}.", delete=False
    ) as handle:
        temporary = Path(handle.name)
        handle.write(content)
    try:
        os.chmod(temporary, mode)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def keep_copy(path):
    target = backup_path(path)
    shutil.copy2(path, target)
    print(f"Backup: {target}")


def review(home, source):
    hooks = home / ".codex/hooks.json"
    config = home / ".codex/config.toml"
    repository = parse_hooks(source, snapshot(source)[1] or b"")
    before = snapshot(hooks)
    link, content = before
    old = {} if content is None else parse_hooks(hooks, content)
    trusted = recorded(read_config(config)[1], hooks)
    new = installable(repository, old)
    listed = ask_codex(new, trusted)

    wanted = list(handlers(new))
    found = sum(place in listed for _, place, _ in wanted)
    if found != len(wanted):
        raise Refused(
            f"Codex couldn't check the hooks: it listed {found} of {len(wanted)} hooks"
        )
    for event, group in removed(old, new):
        print(f"Removed: {event} {json.dumps(group)}")
    approved_before = set(trusted.values())
    pending = [
        (event, place, handler, listed[place]["trustStatus"])
        for event, place, handler in wanted
        if listed[place]["trustStatus"] != "trusted"
        and listed[place]["currentHash"] not in approved_before
    ]
    if pending:
        show(pending, old, new, home)
        if not sys.stdin.isatty():
            raise Refused(
                "hooks need a yes, and this isn't a terminal. Run ./setup.sh in a terminal."
            )
        if not approved():
            raise Refused("the hooks weren't approved.")

    if snapshot(hooks) != before:
        raise Refused(f"{hooks} changed while the question was open. Run setup again.")
    text = read_config(config)[0]
    hashes = {
        f"{hooks}:{place}": listed[place]["currentHash"] for _, place, _ in wanted
    }
    try:
        new_text = with_hashes(text, hashes)
    except ValueError:
        raise Refused(f"can't record the approval in {config}") from None

    replace_hooks = link is not None or content is None or old != new
    if replace_hooks:
        hooks.parent.mkdir(parents=True, exist_ok=True)
        if link is None:
            if content is not None:
                keep_copy(hooks)
        elif not hooks.resolve().is_relative_to(source.parent.resolve()):
            backup(hooks)
        write(hooks, (json.dumps(new, indent=2) + "\n").encode())
    if new_text != text:
        if config.exists():
            keep_copy(config)
        write(config, new_text.encode())
    verdict = "Installed:" if replace_hooks or new_text != text else "OK:"
    middle = " is installed from " if verdict == "OK:" else " from "
    print(f"{verdict} {hooks}{middle}{source}")


def install_hooks(home, source):
    """Review and install the hooks, or exit 1 having changed nothing."""
    try:
        review(home, source)
    except Refused as refusal:
        raise SystemExit(f"Nothing was changed: {refusal}") from None
