"""The hook review at install, against scratch homes and a stand-in for `codex app-server`."""

import builtins
import json
import os
import pty
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import tomllib
from stand_in_codex import snake, trust

from scripts import hook_review

ROOT = Path(__file__).resolve().parents[1]
STAND_IN = Path(__file__).with_name("stand_in_codex.py")
QUESTION = "Install these hooks? Type yes to approve them: "
NOT_APPROVED = "Nothing was changed: the hooks weren't approved."
NEEDS_TERMINAL = (
    "Nothing was changed: hooks need a yes, and this isn't a terminal. "
    "Run ./setup.sh in a terminal."
)
NOT_CHECKED = "Nothing was changed: Codex couldn't check the hooks: "
# Far more than a review takes on a busy machine: the slowest here is told to stop after 1 second.
LIMIT = 15


def command(text, timeout=5, **more):
    return {"type": "command", "command": text, "timeout": timeout, **more}


def group(*handlers, matcher=None):
    named = {} if matcher is None else {"matcher": matcher}
    return {**named, "hooks": list(handlers)}


def openrig(where):
    relay = f'node "/opt/{where}/assets/plugins/openrig-core/hooks/scripts/activity-relay.cjs"'
    return group(command(relay, statusMessage="OpenRig activity"))


def hooks_file(**events):
    return {"description": "test hooks", "hooks": events}


BASE = hooks_file(
    PreToolUse=[
        group(command("echo first")),
        group(command("echo middle", 10), matcher="Bash"),
        group(command("echo last")),
    ],
    SessionStart=[group(command("echo start"), matcher="startup")],
)


def changed(data, event="PreToolUse", at=1, text="echo changed"):
    new = json.loads(json.dumps(data))
    new["hooks"][event][at]["hooks"][0]["command"] = text
    return new


def edited(data, change):
    new = json.loads(json.dumps(data))
    change(new["hooks"])
    return new


def keys(data, path):
    """Every hook's trust key and hash, as the stand-in works them out."""
    found = {}
    for event, groups in data["hooks"].items():
        for g, one in enumerate(groups):
            for h, hook in enumerate(one["hooks"]):
                key = f"{path}:{snake(event)}:{g}:{h}"
                found[key] = trust(event, one.get("matcher"), hook)
    return found


def entries(hashes):
    return "".join(
        f"\n[hooks.state.{json.dumps(key)}]\ntrusted_hash = {json.dumps(value)}\n"
        for key, value in hashes.items()
    )


def alive(pid):
    try:
        status = Path("/proc", pid, "stat").read_text()
    except FileNotFoundError:
        return False
    return status.rpartition(")")[2].split()[0] != "Z"


@contextmanager
def ends_within(seconds):
    """Fail a test whose review hangs, instead of waiting for whatever would stop it."""

    def ring(_signal, _frame):
        raise AssertionError(f"the review didn't end within {seconds} seconds")

    before = signal.signal(signal.SIGALRM, ring)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


class Box(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.home = self.root / "home"
        self.hooks = self.home / ".codex/hooks.json"
        self.config = self.home / ".codex/config.toml"
        self.source = self.root / "codex-config/hooks.json"
        self.log = self.root / "codex.log"
        self.bin = self.root / "bin"
        for folder in (self.hooks.parent, self.source.parent, self.bin):
            folder.mkdir(parents=True)
        program = self.bin / "codex"
        lines = STAND_IN.read_text().split("\n", 1)[1]
        program.write_text(f"#!{sys.executable}\n{lines}")
        program.chmod(0o755)

    def prepare(self, repo=BASE, installed=BASE, trusted=BASE, link=False):
        self.source.write_text(json.dumps(repo, indent=2))
        if link:
            self.hooks.symlink_to(self.source)
        elif installed is not None:
            self.hooks.write_text(json.dumps(installed, indent=2))
        state = {} if trusted is None else keys(trusted, self.hooks)
        self.config.write_text('model = "x"\n' + entries(state))

    def files(self):
        return {
            str(path.relative_to(self.home)): os.readlink(path)
            if path.is_symlink()
            else path.read_bytes()
            for path in self.home.rglob("*")
            if path.is_symlink() or path.is_file()
        }

    def review(
        self, answer=None, fault="", during=None, path=None, append=None, run=None
    ):
        """Run the review; a None answer means stdin isn't a terminal."""
        environment = {
            "PATH": str(self.bin) + ":/usr/bin:/bin" if path is None else path,
            "HOME": str(self.root / "elsewhere"),
            "FAKE_CODEX": fault,
            "FAKE_CODEX_LOG": str(self.log),
        }
        if append:
            environment["FAKE_CODEX_APPEND"] = json.dumps(append)
        real_input = builtins.input

        def asked(prompt):
            if during:
                during()
            return real_input(prompt)

        if answer is None:
            stdin, ends = StringIO("yes\n"), []
        else:
            ours, theirs = pty.openpty()
            os.write(ours, answer)
            stdin, ends = os.fdopen(theirs), [ours]
        output = StringIO()
        self.refusal = None
        try:
            with (
                ends_within(LIMIT),
                patch.dict(os.environ, environment),
                patch.object(sys, "stdin", stdin),
                patch.object(builtins, "input", asked),
                redirect_stdout(output),
            ):
                if run:
                    run()
                else:
                    hook_review.install_hooks(self.home, self.source)
        except SystemExit as stopped:
            self.refusal = stopped.code
        finally:
            stdin.close()
            for end in ends:
                os.close(end)
        self.output = output.getvalue()
        return self.output

    def installed(self):
        self.assertFalse(self.hooks.is_symlink())
        return json.loads(self.hooks.read_text())

    def state(self):
        return tomllib.loads(self.config.read_text()).get("hooks", {}).get("state", {})

    def assertTrusted(self):
        state = self.state()
        for key, value in keys(self.installed(), self.hooks).items():
            self.assertEqual(state.get(key, {}).get("trusted_hash"), value, key)

    def assertRefused(self, line, before):
        self.assertEqual(self.refusal, line)
        self.assertEqual(self.files(), before)

    def backups(self, name="hooks.json"):
        return sorted(self.hooks.parent.glob(f"{name}.bak-*"))

    def children(self):
        return (self.root / "codex.log.child").read_text().split()

    def assertNoChildren(self):
        end = time.monotonic() + 1
        while any(map(alive, self.children())) and time.monotonic() < end:
            time.sleep(0.02)
        self.assertEqual([pid for pid in self.children() if alive(pid)], [])


class InstallTests(Box):
    def test_an_empty_hooks_file_can_replace_existing_hooks(self):
        self.prepare(repo={})
        output = self.review()
        self.assertIsNone(self.refusal)
        self.assertEqual(self.installed(), {"hooks": {}})
        self.assertIn("Removed: PreToolUse", output)

    def test_nested_new_home_is_created_after_approval(self):
        self.home = self.root / "nested/home"
        self.hooks = self.home / ".codex/hooks.json"
        self.config = self.home / ".codex/config.toml"
        self.source.write_text(json.dumps(BASE))
        self.review(b"yes\n")
        self.assertIsNone(self.refusal)
        self.assertEqual(self.installed(), BASE)
        self.assertTrusted()

    def test_backup_names_are_dated(self):
        self.prepare(repo=changed(BASE))
        self.review(b"yes\n")
        self.assertIsNone(self.refusal)
        [backup] = self.backups()
        self.assertRegex(backup.name, r"^hooks\.json\.bak-[0-9]{8}-[0-9]{6}-[0-9]{6}$")

    def test_backup_names_are_dated_in_utc(self):
        self.prepare(repo=changed(BASE))
        self.addCleanup(time.tzset)
        stamp = "%Y%m%d-%H%M%S"
        with patch.dict(os.environ, {"TZ": "Etc/GMT-14"}):
            time.tzset()
            before = time.strftime(stamp, time.gmtime())
            self.review(b"yes\n")
            after = time.strftime(stamp, time.gmtime())
        [saved] = self.backups()
        self.assertTrue(before <= saved.name.split(".bak-")[1][:15] <= after)

    def test_a_home_on_another_filesystem_than_the_temporary_folder(self):
        other = Path("/dev/shm")
        if not other.is_dir() or other.stat().st_dev == self.root.stat().st_dev:
            self.skipTest("needs /dev/shm on its own filesystem")
        self.prepare(repo=changed(BASE))
        with patch.object(tempfile, "tempdir", str(other)):
            self.review(b"yes\n")
        self.assertIsNone(self.refusal)
        self.assertEqual(self.installed(), changed(BASE))
        self.assertTrusted()

    def test_linked_trusted_file_becomes_a_real_file_without_a_question(self):
        self.prepare(link=True)
        output = self.review()
        self.assertIsNone(self.refusal)
        self.assertEqual(self.installed(), BASE)
        self.assertTrusted()
        self.assertNotIn(QUESTION, output)
        self.assertEqual(output, f"Installed: {self.hooks} from {self.source}\n")
        self.assertEqual(self.backups(), [])
        self.assertEqual(self.backups("config.toml"), [])
        self.assertEqual(self.hooks.stat().st_mode & 0o777, 0o600)

    def test_changed_command_is_shown_and_yes_installs_it(self):
        script = self.root / "a script.sh"
        script.write_text("")
        new = changed(BASE, text=f"python3 ~/changed.py '{script}' session")
        self.prepare(repo=new)
        (self.home / "changed.py").write_text("")
        old_bytes = self.hooks.read_bytes()
        old_config = self.config.read_bytes()
        self.hooks.chmod(0o640)
        self.config.chmod(0o640)
        output = self.review(b"yes\n")
        self.assertIsNone(self.refusal)
        now = {"matcher": "Bash", **new["hooks"]["PreToolUse"][1]["hooks"][0]}
        was = {"matcher": "Bash", **BASE["hooks"]["PreToolUse"][1]["hooks"][0]}
        block = (
            "1. PreToolUse: changed\n"
            f"   now: {json.dumps(now)}\n"
            f"   was: {json.dumps(was)}\n"
            f"   script: {self.home}/changed.py\n"
            f"   script: {script}\n"
        )
        self.assertIn(block, output)
        self.assertNotIn("2. ", output)
        removed = json.dumps(BASE["hooks"]["PreToolUse"][1])
        self.assertTrue(output.startswith(f"Removed: PreToolUse {removed}\n{block}"))
        self.assertIn(QUESTION, output)
        self.assertEqual(self.installed(), new)
        self.assertTrusted()
        [saved] = self.backups()
        self.assertEqual(saved.read_bytes(), old_bytes)
        [config_saved] = self.backups("config.toml")
        self.assertEqual(config_saved.read_bytes(), old_config)
        self.assertIn(f"Backup: {saved}\n", output)
        self.assertIn(f"Backup: {config_saved}\n", output)
        self.assertEqual(self.hooks.stat().st_mode & 0o777, 0o640)
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o640)
        self.assertEqual(
            set(self.hooks.parent.iterdir()),
            {self.hooks, self.config, saved, config_saved},
        )

    def test_only_yes_approves(self):
        self.prepare(repo=changed(BASE))
        before = self.files()
        for answer in (b"no\n", b"y\n", b"YES\n", b" yes\n", b"\n", b"\x04"):
            with self.subTest(answer=answer):
                self.review(answer)
                self.assertIn(QUESTION, self.output)
                self.assertRefused(NOT_APPROVED, before)

    def test_without_a_terminal_the_hooks_are_shown_and_nothing_changes(self):
        self.prepare(repo=changed(BASE))
        before = self.files()
        output = self.review()
        self.assertIn("1. PreToolUse: changed\n", output)
        self.assertNotIn(QUESTION, output)
        self.assertRefused(NEEDS_TERMINAL, before)

    def test_setup_exits_1_before_it_makes_any_link(self):
        shutil.copytree(
            ROOT,
            self.source.parent,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(".git", "mutants", "__pycache__"),
        )
        self.prepare(repo=changed(BASE))
        before = self.files()
        result = subprocess.run(
            [str(self.source.parent / "setup.sh"), "--home", str(self.home)],
            env={"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.home)},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            text=True,
            timeout=60,
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr, NEEDS_TERMINAL + "\n")
        self.assertEqual(self.files(), before)
        self.assertFalse((self.home / ".agents").exists())

    def test_new_home_asks_about_every_hook_and_gets_the_profile(self):
        shutil.rmtree(self.hooks.parent)
        self.source.write_text(json.dumps(BASE))
        output = self.review(b"yes\n")
        self.assertIsNone(self.refusal)
        for number, event in enumerate(["PreToolUse"] * 3 + ["SessionStart"], 1):
            self.assertIn(f"{number}. {event}: new\n", output)
        self.assertNotIn("was:", output)
        self.assertEqual(self.installed(), BASE)
        self.assertTrusted()
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.hooks.stat().st_mode & 0o777, 0o600)
        self.assertEqual(set(self.hooks.parent.iterdir()), {self.hooks, self.config})

    def test_second_run_writes_nothing(self):
        self.prepare()
        self.review()
        self.assertIsNone(self.refusal)
        before = self.files()
        stamps = [path.stat().st_mtime_ns for path in (self.hooks, self.config)]
        output = self.review()
        self.assertEqual(output, f"OK: {self.hooks} is installed from {self.source}\n")
        self.assertEqual(self.files(), before)
        self.assertEqual(
            [path.stat().st_mtime_ns for path in (self.hooks, self.config)], stamps
        )

    def test_matching_file_with_an_unapproved_hook_is_asked_about(self):
        self.prepare(trusted=None)
        stamp = self.hooks.stat().st_mtime_ns
        output = self.review(b"yes\n")
        self.assertIn("1. PreToolUse: new\n", output)
        self.assertNotIn("was:", output)
        self.assertTrusted()
        self.assertEqual(self.hooks.stat().st_mtime_ns, stamp)
        self.assertEqual(self.backups(), [])
        self.assertIn(f"Installed: {self.hooks} from {self.source}\n", output)


class SetupOrderTests(Box):
    def test_setup_reports_missing_correct_and_replaced_links(self):
        with patch.object(sys, "path", [str(ROOT / "scripts"), *sys.path]):
            from scripts import setup

        repo = self.root / "repo"
        (repo / "hooks").mkdir(parents=True)
        (repo / "skills").mkdir()
        home = self.root / "new/home"
        with (
            patch.object(setup, "ROOT", repo),
            patch.object(setup, "install_hooks"),
            patch.object(setup, "install_profile_config"),
        ):
            output = StringIO()
            with redirect_stdout(output):
                setup.install(home)
            self.assertIn(
                "Pending: global-rules.md; no link created\n", output.getvalue()
            )
            for name, target in (
                ("hooks", home / ".codex/hooks"),
                ("skills", home / ".agents/skills"),
            ):
                self.assertTrue(target.is_symlink(), name)
                self.assertEqual(target.resolve(), repo / name)
                self.assertIn(f"Linked: {target} -> {repo / name}\n", output.getvalue())

            output = StringIO()
            with redirect_stdout(output):
                setup.install(home)
            self.assertIn(
                f"OK: {home / '.codex/hooks'} -> {repo / 'hooks'}\n", output.getvalue()
            )
            self.assertIn(
                f"OK: {home / '.agents/skills'} -> {repo / 'skills'}\n",
                output.getvalue(),
            )

            other = self.root / "other"
            other.mkdir()
            target = home / ".codex/hooks"
            target.unlink()
            target.symlink_to(other)
            output = StringIO()
            with redirect_stdout(output):
                setup.install(home)
            self.assertEqual(target.resolve(), repo / "hooks")
            [saved] = sorted(target.parent.glob("hooks.bak-*"))
            self.assertEqual(saved.resolve(), other)
            self.assertIn(f"Backup: {saved}\n", output.getvalue())

    def setup_main(self, answer=None):
        arguments = ["setup.py", "--home", str(self.home)]
        with patch.object(sys, "path", [str(ROOT / "scripts"), *sys.path]):
            from scripts import setup

            with patch.object(sys, "argv", arguments):
                return self.review(answer, run=setup.main)

    def test_a_refusal_comes_before_any_link(self):
        before = self.files()
        self.setup_main()
        self.assertRefused(NEEDS_TERMINAL, before)
        self.assertFalse((self.home / ".agents").exists())

    def test_after_a_yes_the_other_pieces_are_linked(self):
        rules = self.hooks.parent / "AGENTS.md"
        rules.write_text("mine")
        output = self.setup_main(b"yes\n")
        self.assertIsNone(self.refusal)
        # A new home has no OpenRig groups to keep, so the repository's aren't installed.
        repository = json.loads((ROOT / "hooks.json").read_text())
        self.assertEqual(
            self.installed(), hook_review.installable(repository, {"hooks": {}})
        )
        self.assertNotIn("activity-relay", self.hooks.read_text())
        self.assertEqual(rules.resolve(), ROOT / "global-rules.md")
        [saved] = self.backups("AGENTS.md")
        self.assertEqual(saved.read_text(), "mine")
        self.assertIn(f"Backup: {saved}\n", output)

    def test_new_home_gets_the_profile_and_trusted_hooks(self):
        shutil.rmtree(self.hooks.parent)
        self.assertFalse(self.hooks.parent.exists())

        self.setup_main(b"yes\n")

        self.assertIsNone(self.refusal)
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            tomllib.loads(self.config.read_text())["default_permissions"], "mark"
        )
        self.assertTrusted()


class OpenRigTests(Box):
    def with_openrig(self, where):
        def add(hooks):
            for event in (
                "SessionStart",
                "UserPromptSubmit",
                "Stop",
                "PermissionRequest",
            ):
                hooks.setdefault(event, []).append(openrig(where))

        return edited(BASE, add)

    def test_groups_come_from_the_installed_file_once_each(self):
        kept = self.with_openrig("new")
        self.prepare(repo=self.with_openrig("old"), installed=kept, trusted=kept)
        output = self.review()
        self.assertIsNone(self.refusal)
        self.assertEqual(self.installed(), kept)
        self.assertTrusted()
        self.assertNotIn(QUESTION, output)
        self.assertNotIn("Removed:", output)

    def test_of_two_groups_in_one_event_the_first_is_kept(self):
        kept = self.with_openrig("new")
        twice = edited(kept, lambda hooks: hooks["Stop"].append(openrig("second")))
        self.prepare(installed=twice, trusted=twice)
        output = self.review()
        self.assertEqual(self.installed(), kept)
        self.assertEqual(
            output.count("Removed:"), 1, "only the second group is removed"
        )
        self.assertIn(f"Removed: Stop {json.dumps(openrig('second'))}\n", output)

    def test_near_misses_are_ordinary_hooks(self):
        def variant(change):
            one = openrig("new")
            change(one)
            return one

        relay = openrig("new")["hooks"][0]["command"]
        near = {
            "timeout": lambda g: g["hooks"][0].update(timeout=10),
            "group key": lambda g: g.update(matcher="x"),
            "handler key": lambda g: g["hooks"][0].update(more=1),
            "status": lambda g: g["hooks"][0].update(statusMessage="Other"),
            "type": lambda g: g["hooks"][0].update(type="prompt"),
            "two handlers": lambda g: g["hooks"].append(dict(g["hooks"][0])),
            "no quotes": lambda g: g["hooks"][0].update(command=relay.replace('"', "")),
            "more words": lambda g: g["hooks"][0].update(command=relay + " x"),
            "other script": lambda g: g["hooks"][0].update(
                command=relay.replace("activity-relay", "other")
            ),
        }
        for name, change in near.items():
            with self.subTest(name=name):
                one = variant(change)
                installed = edited(
                    BASE, lambda hooks, one=one: hooks.update(Stop=[one])
                )
                self.assertEqual(hook_review.installable(BASE, installed), BASE)
        installed = edited(BASE, lambda hooks: hooks.update(Stop=[openrig("new")]))
        self.assertEqual(hook_review.installable(BASE, installed), installed)

    def test_a_group_the_repository_lacks_is_printed_and_backed_up(self):
        unknown = group(command("echo unknown"))
        installed = edited(BASE, lambda hooks: hooks.update(Stop=[unknown]))
        self.prepare(installed=installed, trusted=installed)
        output = self.review()
        self.assertIn(f"Removed: Stop {json.dumps(unknown)}\n", output)
        self.assertEqual(self.installed(), BASE)
        [saved] = self.backups()
        self.assertEqual(json.loads(saved.read_text()), installed)


class MoveTests(Box):
    def test_swapped_groups_are_not_asked_about(self):
        swapped = edited(BASE, lambda hooks: hooks["PreToolUse"].reverse())
        self.prepare(repo=swapped)
        output = self.review()
        self.assertIsNone(self.refusal)
        self.assertNotIn(QUESTION, output)
        self.assertEqual(self.installed(), swapped)
        self.assertTrusted()

    def test_a_hook_moved_to_another_event_is_asked_about(self):
        def move(hooks):
            hooks["PostToolUse"] = [hooks["PreToolUse"].pop()]

        self.prepare(repo=edited(BASE, move))
        output = self.review(b"yes\n")
        self.assertIn("1. PostToolUse: new\n", output)
        self.assertNotIn("2. ", output)
        self.assertTrusted()

    def test_a_hook_put_in_front_is_the_only_one_asked_about(self):
        inserted = group(command("echo inserted"))
        self.prepare(
            repo=edited(BASE, lambda hooks: hooks["PreToolUse"].insert(0, inserted))
        )
        output = self.review(b"yes\n")
        self.assertIn(
            f"1. PreToolUse: new\n   now: {json.dumps(inserted['hooks'][0])}\n", output
        )
        self.assertNotIn("was:", output)
        self.assertNotIn("2. ", output)
        self.assertTrusted()

    def test_a_link_elsewhere_is_kept_under_a_backup_name(self):
        for exists in (True, False):
            with self.subTest(exists=exists):
                target = self.root / f"elsewhere-{exists}.json"
                if exists:
                    target.write_text(json.dumps(BASE))
                self.hooks.unlink(missing_ok=True)
                for old in self.backups():
                    old.unlink()
                self.source.write_text(json.dumps(BASE))
                self.hooks.symlink_to(target)
                state = keys(BASE, self.hooks) if exists else {}
                self.config.write_text(entries(state))
                output = self.review(b"yes\n")
                self.assertIsNone(self.refusal)
                self.assertEqual(self.installed(), BASE)
                [saved] = self.backups()
                self.assertEqual(os.readlink(saved), str(target))
                self.assertIn(f"Backup: {saved}\n", output)
                self.assertEqual(output.count(": new\n"), 0 if exists else 4)

    def test_trust_under_the_link_target_does_not_count(self):
        self.prepare(link=True, trusted=None)
        self.config.write_text(entries(keys(BASE, self.source)))
        before = self.files()
        output = self.review()
        self.assertEqual(output.count(": new\n"), 4)
        self.assertNotIn("was:", output)
        self.assertRefused(NEEDS_TERMINAL, before)


class ScriptTests(Box):
    def scripts(self, text):
        self.prepare(repo=changed(BASE, text=text))
        output = self.review()
        return [
            line.removeprefix("   script: ")
            for line in output.splitlines()
            if line.startswith("   script: ")
        ]

    def test_a_command_that_cannot_be_split_has_no_script_line(self):
        script = self.root / "x.sh"
        script.write_text("")
        self.assertEqual(self.scripts(f"{script} 'open"), [])

    def test_only_existing_files_are_scripts(self):
        missing = self.root / "missing.sh"
        folder = self.root
        self.assertEqual(self.scripts(f"{missing} {folder} {'x' * 5000}"), [])

    def test_a_relative_word_is_not_looked_up_in_the_callers_folder(self):
        self.assertTrue(Path("setup.sh").is_file())
        self.assertEqual(self.scripts("bash setup.sh"), [])

    def test_a_hook_without_a_command_has_no_script_line(self):
        new = edited(
            BASE, lambda hooks: hooks["PreToolUse"][1]["hooks"][0].pop("command")
        )
        self.prepare(repo=new)
        self.assertNotIn("script:", self.review())

    def test_a_script_path_cannot_print_terminal_escape_codes(self):
        script = self.root / "name\x1b[2J.sh"
        script.write_text("")
        self.assertEqual(
            self.scripts(str(script)), [str(script).replace("\x1b", "\\u001b")]
        )


class CodexTests(Box):
    def test_a_non_json_codex_line_is_one_refusal(self):
        self.prepare(repo=changed(BASE))
        before = self.files()
        self.review(b"yes\n", "malformed")
        self.assertRefused(
            NOT_CHECKED + "invalid response from codex app-server", before
        )

    def test_codex_stderr_is_not_printed_during_a_successful_review(self):
        self.prepare()
        with tempfile.TemporaryFile() as captured:
            saved = os.dup(2)
            try:
                os.dup2(captured.fileno(), 2)
                self.review(fault="stderr")
            finally:
                os.dup2(saved, 2)
                os.close(saved)
            captured.seek(0)
            self.assertEqual(captured.read(), b"")
        self.assertIsNone(self.refusal)

    def test_an_error_without_a_message_keeps_codex_details(self):
        self.prepare(repo=changed(BASE))
        before = self.files()
        self.review(b"yes\n", "opaque-error")
        self.assertRefused(NOT_CHECKED + "{'code': -32603}", before)

    def test_codex_is_asked_in_a_temporary_home_that_is_removed(self):
        self.prepare(repo=changed(BASE))
        for answer, fault in ((b"no\n", ""), (b"yes\n", "silent"), (b"yes\n", "")):
            with self.subTest(fault=fault), patch.object(hook_review, "TIMEOUT", 1):
                (self.root / "codex.log.asked").unlink(missing_ok=True)
                self.review(answer, fault)
                asked = json.loads((self.root / "codex.log.asked").read_text())
                folder = asked["cwd"]
                self.assertEqual(
                    asked, {"cwd": folder, "cwds": [folder], "HOME": folder}
                )
                self.assertEqual(self.log.read_text().split()[-1], folder)
                self.assertNotEqual(Path(folder), self.home)
                self.assertFalse(Path(folder).exists())

    def test_every_failure_changes_nothing_and_names_the_reason(self):
        reasons = {
            "error": "the list failed",
            "exit": "codex app-server exited early",
            "fewer": "it listed 3 of 4 hooks",
            "warning": "one hook was skipped",
            "errors": "one hook failed to load",
            "silent": "no answer within 1 seconds",
        }
        self.prepare(repo=changed(BASE))
        before = self.files()
        for fault, reason in reasons.items():
            with self.subTest(fault=fault), patch.object(hook_review, "TIMEOUT", 1):
                self.review(b"yes\n", fault)
                self.assertRefused(NOT_CHECKED + reason, before)
                if fault == "silent":
                    self.assertNoChildren()

    def test_a_codex_that_stops_reading_has_exited_early(self):
        self.prepare(repo=changed(BASE))
        before = self.files()
        self.review(b"yes\n", "deaf")
        self.assertRefused(NOT_CHECKED + "codex app-server exited early", before)

    def test_hooks_from_other_files_are_not_counted_or_asked_about(self):
        self.prepare()
        output = self.review(fault="foreign")
        self.assertIsNone(self.refusal)
        self.assertNotIn(QUESTION, output)
        self.assertNotIn(": new", output)

    def test_an_answer_without_warnings_or_errors_is_accepted(self):
        self.prepare()
        self.review(fault="no-lists")
        self.assertIsNone(self.refusal)

    def test_no_codex_on_path(self):
        self.prepare(repo=changed(BASE))
        before = self.files()
        self.review(b"yes\n", path=str(self.root))
        self.assertRefused(NOT_CHECKED + "codex isn't on PATH", before)

    def test_a_codex_that_cannot_start_is_reported(self):
        self.prepare(repo=changed(BASE))
        (self.bin / "codex").write_text("#!/no/such/interpreter\n")
        before = self.files()
        self.review(b"yes\n", path=str(self.bin))
        self.assertTrue(self.refusal.startswith(NOT_CHECKED), self.refusal)
        self.assertIn("No such file or directory", self.refusal)
        self.assertEqual(self.files(), before)

    def test_nothing_codex_started_is_left_after_an_answer(self):
        self.prepare()
        for fault in ("orphan", "linger"):
            with self.subTest(fault=fault), patch.object(hook_review, "TIMEOUT", 1):
                (self.root / "codex.log.child").unlink(missing_ok=True)
                self.review(fault=fault)
                self.assertIsNone(self.refusal)
                self.assertNoChildren()


class FileTests(Box):
    def test_an_existing_hash_and_its_comment_are_left_alone(self):
        self.prepare()
        original = self.config.read_text()
        key = f"{self.hooks}:pre_tool_use:0:0"
        digest = keys(BASE, self.hooks)[key]
        original = original.replace(
            f'trusted_hash = "{digest}"', f'trusted_hash = "{digest}" # approved', 1
        )
        self.config.write_text(original)
        self.review()
        self.assertIsNone(self.refusal)
        self.assertEqual(self.config.read_text(), original)
        self.assertEqual(self.backups("config.toml"), [])

    def test_new_hash_goes_in_its_empty_table_with_indented_header(self):
        self.prepare(trusted=None)
        key = f"{self.hooks}:pre_tool_use:0:0"
        self.config.write_text(
            'trusted_hash = "other"\n'
            f"  [hooks.state.{json.dumps(key)}]\n"
            "[tui]\nwide = true\n"
        )
        self.review(b"yes\n")
        self.assertIsNone(self.refusal)
        parsed = tomllib.loads(self.config.read_text())
        self.assertEqual(parsed["trusted_hash"], "other")
        self.assertEqual(parsed["tui"], {"wide": True})
        self.assertTrusted()

    def test_a_hooks_path_that_cannot_be_read_is_named(self):
        self.prepare(installed=None)
        self.hooks.mkdir()
        self.review(b"yes\n")
        self.assertTrue(
            self.refusal.startswith(f"Nothing was changed: can't read {self.hooks}: "),
            self.refusal,
        )
        self.assertIn("Is a directory", self.refusal)

    def test_an_edit_that_would_touch_a_text_value_changes_nothing(self):
        self.prepare(repo=changed(BASE))
        table = f"[hooks.state.{json.dumps(f'{self.hooks}:pre_tool_use:1:0')}]"
        self.config.write_text(f'note = """\n{table}\ntrusted_hash = "x"\n"""\n')
        before = self.files()
        self.review(b"yes\n")
        self.assertRefused(
            f"Nothing was changed: can't record the approval in {self.config}", before
        )

    def test_a_file_that_does_not_parse_is_named(self):
        for path, text in (
            (self.hooks, "{not json"),
            (self.hooks, '{"hooks": []}'),
            (self.hooks, '{"hooks": {"Stop": [{}]}}'),
            (self.hooks, "[]"),
            (self.config, "[broken"),
            (self.source, "{not json"),
        ):
            with self.subTest(path=path.name, text=text):
                self.hooks.unlink(missing_ok=True)
                self.prepare()
                path.write_text(text)
                before = self.files()
                self.review(b"yes\n")
                self.assertTrue(
                    self.refusal.startswith(
                        f"Nothing was changed: can't read {path}: "
                    ),
                    self.refusal,
                )
                self.assertNotIn("\n", self.refusal)
                self.assertNotIn(": None", self.refusal)
                self.assertEqual(self.files(), before)

    def test_json_that_is_not_a_hooks_file_is_named_as_such(self):
        self.prepare()
        self.hooks.write_text("[]")
        before = self.files()
        self.review(b"yes\n")
        self.assertRefused(
            f"Nothing was changed: can't read {self.hooks}: not a Codex hooks file",
            before,
        )

    def test_a_comment_on_an_unchanged_hash_stays_when_another_changes(self):
        self.prepare(repo=changed(BASE))
        digest = keys(BASE, self.hooks)[f"{self.hooks}:pre_tool_use:0:0"]
        line = f'trusted_hash = "{digest}"'
        self.config.write_text(
            self.config.read_text().replace(line, f"{line} # mine", 1)
        )
        self.review(b"yes\n")
        self.assertIsNone(self.refusal)
        self.assertTrusted()
        self.assertIn(f"{line} # mine\n", self.config.read_text())

    def test_a_home_path_beyond_the_basic_plane_can_be_approved(self):
        self.home = self.root / "home-\U0001f600"
        self.hooks = self.home / ".codex/hooks.json"
        self.config = self.home / ".codex/config.toml"
        self.hooks.parent.mkdir(parents=True)
        self.prepare(trusted=None)
        self.review(b"yes\n")
        self.assertIsNone(self.refusal)
        parsed = tomllib.loads(self.config.read_text())["hooks"]["state"]
        self.assertEqual(
            {key: entry["trusted_hash"] for key, entry in parsed.items()},
            keys(BASE, self.hooks),
        )

    def test_a_linked_config_is_refused(self):
        self.prepare()
        target = self.home / "target.toml"
        self.config.rename(target)
        self.config.symlink_to(target)
        before = self.files()
        self.review(b"yes\n")
        self.assertRefused(
            f"Nothing was changed: refusing to edit the symlinked {self.config}", before
        )

    def test_only_the_installed_hooks_hashes_differ_after_a_yes(self):
        self.prepare(repo=changed(BASE))
        key = f"{self.hooks}:pre_tool_use:1:0"
        text = (
            "# mine\nmodel = 'x'  # keep\nlist = [\n  [1],\n]\n\n[hooks.state.\"/other:stop:0:0\"]\n"
            'trusted_hash = "sha256:other"\n'
            + entries(keys(BASE, self.hooks)).replace(
                f"[hooks.state.{json.dumps(key)}]\n",
                f"[hooks.state.{json.dumps(key)}]\nenabled = true\n",
            )
            + "\n[tui]\nwide = true\n"
        )
        self.config.write_text(text)
        self.review(b"yes\n")
        self.assertIsNone(self.refusal)
        expected = tomllib.loads(text)
        new_hash = keys(changed(BASE), self.hooks)[key]
        expected["hooks"]["state"][key]["trusted_hash"] = new_hash
        self.assertEqual(tomllib.loads(self.config.read_text()), expected)
        old_hash = keys(BASE, self.hooks)[key]
        self.assertEqual(self.config.read_text(), text.replace(old_hash, new_hash))

    def test_an_entry_without_a_hash_gets_one(self):
        self.prepare(trusted=None)
        key = f"{self.hooks}:pre_tool_use:0:0"
        self.config.write_text(f"[hooks.state.{json.dumps(key)}]\nenabled = true")
        self.review(b"yes\n")
        self.assertIsNone(self.refusal)
        self.assertTrusted()
        self.assertIs(self.state()[key]["enabled"], True)

    def test_an_edit_that_cannot_be_made_changes_nothing(self):
        self.prepare(repo=changed(BASE))
        inline = ", ".join(
            f"{json.dumps(key)} = {{ trusted_hash = {json.dumps(value)} }}"
            for key, value in keys(BASE, self.hooks).items()
        )
        self.config.write_text(f"[hooks]\nstate = {{ {inline} }}\n")
        before = self.files()
        self.review(b"yes\n")
        self.assertRefused(
            f"Nothing was changed: can't record the approval in {self.config}", before
        )

    def add(self, text):
        with self.config.open("a") as handle:
            handle.write(text)

    def test_a_setting_added_while_the_question_is_open_stays(self):
        self.prepare(repo=changed(BASE))
        addition = '\n[projects."/new"]\ntrust_level = "trusted"\n'
        self.review(b"yes\n", during=lambda: self.add(addition))
        self.assertIsNone(self.refusal)
        self.assertTrusted()
        self.assertIn(addition, self.config.read_text())

    def test_a_setting_added_while_codex_answers_stays(self):
        swapped = edited(BASE, lambda hooks: hooks["PreToolUse"].reverse())
        self.prepare(repo=swapped)
        addition = '\n[projects."/new"]\ntrust_level = "trusted"\n'
        output = self.review(append=[str(self.config), addition])
        self.assertNotIn(QUESTION, output)
        self.assertTrusted()
        self.assertIn(addition, self.config.read_text())

    def test_a_config_made_unreadable_meanwhile_stops_the_write(self):
        self.prepare(repo=changed(BASE))
        hooks = self.hooks.read_bytes()
        self.review(b"yes\n", during=lambda: self.add("[broken"))
        self.assertTrue(
            self.refusal.startswith(f"Nothing was changed: can't read {self.config}: ")
        )
        self.assertEqual(self.hooks.read_bytes(), hooks)
        self.assertEqual(self.backups(), [])

    def test_hooks_changed_while_the_question_is_open_are_left(self):
        self.prepare(repo=changed(BASE))
        config = self.config.read_bytes()
        self.review(b"yes\n", during=lambda: self.hooks.write_text("{}"))
        self.assertEqual(
            self.refusal,
            f"Nothing was changed: {self.hooks} changed while the question was open. "
            "Run setup again.",
        )
        self.assertEqual(self.hooks.read_text(), "{}")
        self.assertEqual(self.config.read_bytes(), config)
        self.assertEqual(self.backups(), [])


if __name__ == "__main__":
    unittest.main()
