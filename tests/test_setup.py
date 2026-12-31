"""Exercise the installer against disposable home directories."""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import tomllib
from stand_in_codex import snake, trust

from scripts import merge_config

ROOT = Path(__file__).resolve().parents[1]
PROFILE_MEMORIES = tomllib.loads((ROOT / "mark.config.toml").read_text())["memories"]
PROFILE_MARK = tomllib.loads((ROOT / "mark.config.toml").read_text())["permissions"][
    "mark"
]


def install(home, profile=ROOT / "mark.config.toml"):
    output = StringIO()
    with redirect_stdout(output):
        result = merge_config.install_profile_config(home, profile)
    return result, output.getvalue()


def configured_line(config):
    return f"Configured: {config} defaults to the sandboxed mark profile and keeps machine settings\n"


def ok_line(config):
    return f"OK: {config} already has the sandboxed mark default and profile\n"


def setup_env(home):
    return {"HOME": str(home), "PATH": os.environ["PATH"]}


def trusted_hooks(home):
    """Install the repository's hooks in a home, trusted, with a stand-in codex to say so."""
    installed = home / ".codex/hooks.json"
    installed.write_text((ROOT / "hooks.json").read_text())
    program = home / "bin/codex"
    program.parent.mkdir()
    stand_in = (ROOT / "tests/stand_in_codex.py").read_text().split("\n", 1)[1]
    program.write_text(f"#!{sys.executable}\n{stand_in}")
    program.chmod(0o755)
    return "".join(
        f"\n[hooks.state.{json.dumps(f'{installed.resolve()}:{snake(event)}:{g}:{h}')}]\n"
        f"trusted_hash = {json.dumps(trust(event, group.get('matcher'), hook))}\n"
        for event, groups in json.loads(installed.read_text())["hooks"].items()
        for g, group in enumerate(groups)
        for h, hook in enumerate(group["hooks"])
    )


def profile_memories_in(parsed):
    return {key: parsed["memories"][key] for key in PROFILE_MEMORIES}


class SetupTests(unittest.TestCase):
    def test_profile_declares_terminal_wait_ceiling(self):
        profile = tomllib.loads((ROOT / "mark.config.toml").read_text())
        self.assertIn("background_terminal_max_timeout", profile)
        value = profile["background_terminal_max_timeout"]
        self.assertIs(type(value), int)
        self.assertEqual(value, 3600000)

    def test_install_places_terminal_ceiling_at_top_level(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            config = home / ".codex/config.toml"
            config.parent.mkdir()
            config.write_text(
                'model = "gpt-6-sol"\n[tui]\nscreen_reader_detection_done = true\n'
            )
            install(home)
            result = config.read_text()
            parsed = tomllib.loads(result)
            value = parsed["background_terminal_max_timeout"]
            self.assertIs(type(value), int)
            self.assertEqual(value, 3600000)
            self.assertEqual(
                result.count("background_terminal_max_timeout = 3600000"), 1
            )
            self.assertLess(
                result.index("background_terminal_max_timeout = 3600000"),
                result.index("["),
            )
            self.assertEqual(parsed["model"], "gpt-6-sol")
            self.assertTrue(parsed["tui"]["screen_reader_detection_done"])

    def test_merge_replaces_only_top_level_terminal_ceiling(self):
        profile = (ROOT / "mark.config.toml").read_text()
        cases = (
            (
                'model = "x"\nbackground_terminal_max_timeout = 300000\n[tui]\na = 1\n',
                "tui",
            ),
            ('"background_terminal_max_timeout" = 300000\n', None),
            ("[profiles.fast]\nbackground_terminal_max_timeout = 5000\n", "fast"),
        )
        for base, nested in cases:
            with self.subTest(base=base):
                result = merge_config.merged_config(base, profile)
                parsed = tomllib.loads(result)
                self.assertIs(type(parsed["background_terminal_max_timeout"]), int)
                self.assertEqual(parsed["background_terminal_max_timeout"], 3600000)
                self.assertEqual(
                    result.count("background_terminal_max_timeout = 3600000"), 1
                )
                if nested == "tui":
                    self.assertEqual(parsed["model"], "x")
                    self.assertEqual(parsed["tui"]["a"], 1)
                if nested == "fast":
                    self.assertEqual(
                        parsed["profiles"]["fast"]["background_terminal_max_timeout"],
                        5000,
                    )

    def test_merge_reads_terminal_ceiling_from_profile(self):
        profile = (
            (ROOT / "mark.config.toml")
            .read_text()
            .replace(
                "background_terminal_max_timeout = 3600000",
                "background_terminal_max_timeout = 1800000",
                1,
            )
        )
        parsed = tomllib.loads(merge_config.merged_config("", profile))
        self.assertEqual(parsed["background_terminal_max_timeout"], 1800000)

    def test_merge_accepts_smallest_positive_terminal_ceiling(self):
        profile = (
            (ROOT / "mark.config.toml")
            .read_text()
            .replace(
                "background_terminal_max_timeout = 3600000",
                "background_terminal_max_timeout = 1",
                1,
            )
        )
        result = merge_config.merged_config('model = "gpt-6-sol"\n', profile)
        self.assertEqual(result.splitlines()[1], "background_terminal_max_timeout = 1")
        value = tomllib.loads(result)["background_terminal_max_timeout"]
        self.assertIs(type(value), int)
        self.assertEqual(value, 1)

    def test_merge_rejects_invalid_terminal_ceiling(self):
        profile = (ROOT / "mark.config.toml").read_text()
        message = "^mark.config.toml must set background_terminal_max_timeout to a positive whole number of milliseconds$"
        for replacement in ("true", '"3600000"', "0", "-1", "3600000.0", None):
            with self.subTest(replacement=replacement):
                line = (
                    "background_terminal_max_timeout = " + replacement + "\n"
                    if replacement is not None
                    else ""
                )
                changed = profile.replace(
                    "background_terminal_max_timeout = 3600000\n", line, 1
                )
                with self.assertRaisesRegex(ValueError, message):
                    merge_config.merged_config("", changed)

    def test_install_repairs_terminal_ceiling_and_is_repeatable(self):
        for replacement in (
            "background_terminal_max_timeout = 300000",
            "",
            "background_terminal_max_timeout = 3600000.0",
        ):
            with (
                self.subTest(replacement=replacement),
                tempfile.TemporaryDirectory() as directory,
            ):
                home = Path(directory)
                install(home)
                config = home / ".codex/config.toml"
                changed = config.read_text().replace(
                    "background_terminal_max_timeout = 3600000", replacement, 1
                )
                config.write_text(changed)
                _, output = install(home)
                backups = list(config.parent.glob("config.toml.bak-*"))
                self.assertEqual(len(backups), 1)
                self.assertEqual(
                    output, f"Backup: {backups[0]}\n" + configured_line(config)
                )
                parsed = tomllib.loads(config.read_text())
                self.assertIs(type(parsed["background_terminal_max_timeout"]), int)
                self.assertEqual(parsed["background_terminal_max_timeout"], 3600000)
                before = config.read_bytes()
                _, output = install(home)
                self.assertEqual(output, ok_line(config))
                self.assertEqual(config.read_bytes(), before)

    def test_install_rejects_profile_without_terminal_ceiling(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            profile = home / "profile.toml"
            profile.write_text(
                (ROOT / "mark.config.toml")
                .read_text()
                .replace("background_terminal_max_timeout = 3600000\n", "", 1)
            )
            with self.assertRaisesRegex(
                ValueError,
                "^mark.config.toml must set background_terminal_max_timeout to a positive whole number of milliseconds$",
            ):
                install(home, profile)

    def test_install_restores_missing_mark_permissions_table(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            config = home / ".codex/config.toml"
            config.parent.mkdir()
            config.write_text(
                'default_permissions = "mark"\n'
                "background_terminal_max_timeout = 3600000\n"
            )
            _, output = install(home)
            backups = list(config.parent.glob("config.toml.bak-*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(
                output, f"Backup: {backups[0]}\n" + configured_line(config)
            )
            self.assertEqual(
                tomllib.loads(config.read_text())["permissions"]["mark"], PROFILE_MARK
            )

    def test_install_unchanged_big_integer_memory_setting_reports_ok(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            config = home / ".codex/config.toml"
            config.parent.mkdir()
            config.write_text('model = "gpt-6-sol"\n')
            profile = home / "profile.toml"
            profile.write_text(
                (ROOT / "mark.config.toml")
                .read_text()
                .replace("[memories]\n", "[memories]\nmax_unused_days = 1000\n", 1)
            )
            install(home, profile)
            before = config.read_bytes()
            _, output = install(home, profile)
            self.assertEqual(output, ok_line(config))
            self.assertEqual(config.read_bytes(), before)

    def test_profile_merge_preserves_machine_state_and_is_repeatable(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            config = home / ".codex/config.toml"
            config.parent.mkdir()
            original = (
                'model = "gpt-6-sol"\n[tui]\nscreen_reader_detection_done = true\n'
            ) + trusted_hooks(home)
            config.write_text(original)

            command = [str(ROOT / "setup.sh"), "--home", str(home)]
            env = setup_env(home)
            env["PATH"] = f"{home / 'bin'}:{env['PATH']}"
            first = subprocess.run(
                command, text=True, capture_output=True, check=True, env=env
            )
            after_first = config.read_text()
            second = subprocess.run(
                command, text=True, capture_output=True, check=True, env=env
            )

            self.assertIn("Configured:", first.stdout)
            self.assertIn(
                "already has the sandboxed mark default and profile", second.stdout
            )
            self.assertEqual(after_first, config.read_text())
            self.assertEqual(len(list(config.parent.glob("config.toml.bak-*"))), 1)
            self.assertEqual(
                next(config.parent.glob("config.toml.bak-*")).read_text(), original
            )
            parsed = tomllib.loads(after_first)
            self.assertEqual(parsed["model"], "gpt-6-sol")
            self.assertTrue(parsed["tui"]["screen_reader_detection_done"])
            self.assertEqual(parsed["default_permissions"], "mark")
            self.assertEqual(parsed["permissions"]["mark"], PROFILE_MARK)
            self.assertEqual(parsed["memories"], PROFILE_MEMORIES)
            for name in ("AGENTS.md", "hooks", "mark.config.toml"):
                self.assertTrue((home / ".codex" / name).is_symlink())
            self.assertFalse((home / ".codex/hooks.json").is_symlink())
            self.assertTrue((home / ".codex/hooks.json").is_file())
            self.assertEqual(
                (home / ".codex/AGENTS.md").resolve(), ROOT / "global-rules.md"
            )

    def test_existing_memories_and_other_permission_profiles_survive(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            config = home / ".codex/config.toml"
            config.parent.mkdir()
            config.write_text(
                'default_permissions = ":workspace"\n'
                "[memories]\nuse_memories = false\nmax_unused_days = 45\n"
                '[permissions.other]\nextends = ":read-only"\n'
            )
            install(home)
            first = config.read_text()
            install(home)
            self.assertEqual(first, config.read_text())
            parsed = tomllib.loads(first)
            self.assertEqual(parsed["default_permissions"], "mark")
            self.assertEqual(parsed["permissions"]["other"]["extends"], ":read-only")
            self.assertEqual(profile_memories_in(parsed), PROFILE_MEMORIES)
            self.assertEqual(parsed["memories"]["max_unused_days"], 45)

    def test_profile_memory_settings_must_be_true_or_false(self):
        profile = (
            'default_permissions = "mark"\nbackground_terminal_max_timeout = 3600000\n'
            '[permissions.mark]\nextends = ":workspace"\n'
            '[memories]\ngenerate_memories = true\nuse_memories = "yes"\n'
        )
        with self.assertRaisesRegex(
            ValueError,
            "^mark.config.toml must set generate_memories and use_memories to true or false$",
        ):
            merge_config.merged_config("", profile)

    def test_runtime_hook_state_does_not_trigger_rewrite(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            install(home)
            config = home / ".codex/config.toml"
            config.write_text(
                config.read_text()
                + '\n[hooks.state.example]\ntrusted_hash = "sample"\n'
            )
            before = config.read_text()
            _, second_output = install(home)
            self.assertEqual(config.read_text(), before)
            self.assertEqual(second_output, ok_line(config))

    def test_inline_and_dotted_machine_settings_merge(self):
        examples = (
            "memories = { use_memories = true, disable_on_external_context = true }\n",
            "memories.use_memories = true\nmemories.disable_on_external_context = true\n",
            '[permissions]\nmark = { extends = ":read-only" }\nother = { extends = ":workspace" }\n',
            'permissions.mark = { extends = ":read-only" }\n',
            'permissions = { mark = { extends = ":read-only" }, other = { extends = ":workspace" } }\n',
            '"default_permissions" = ":workspace"\n[memories]\n"use_memories" = true\n[permissions."mark"]\nextends = ":read-only"\n',
            'permissions = { mark = { extends = ":read-only" }, "my.profile" = { extends = ":workspace" } }\n',
            '[permissions.mark]\nextends = ":read-only"\n[[my_tools]]\nname = "keep"\n',
            'developer_instructions = """\n[memories]\nuse_memories = true\n[permissions.mark]\nkeep this text\n"""\n[permissions.mark]\nextends = ":read-only"\n',
        )
        for original in examples:
            with (
                self.subTest(original=original),
                tempfile.TemporaryDirectory() as directory,
            ):
                home = Path(directory)
                config = home / ".codex/config.toml"
                config.parent.mkdir()
                config.write_text(original)
                install(home)
                first = config.read_text()
                install(home)
                self.assertEqual(first, config.read_text())
                parsed = tomllib.loads(first)
                self.assertEqual(parsed["default_permissions"], "mark")
                self.assertEqual(parsed["permissions"]["mark"], PROFILE_MARK)
                self.assertEqual(profile_memories_in(parsed), PROFILE_MEMORIES)
                if "other" in original:
                    self.assertEqual(
                        parsed["permissions"]["other"]["extends"], ":workspace"
                    )
                if "my.profile" in original:
                    self.assertEqual(
                        parsed["permissions"]["my.profile"]["extends"], ":workspace"
                    )
                if "my_tools" in original:
                    self.assertEqual(parsed["my_tools"], [{"name": "keep"}])
                if "developer_instructions" in original:
                    self.assertEqual(
                        parsed["developer_instructions"],
                        tomllib.loads(original)["developer_instructions"],
                    )

    def test_install_into_empty_home(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            config = home / ".codex/config.toml"
            result, output = install(home)
            self.assertIsNone(result)
            self.assertEqual(output, configured_line(config))
            self.assertTrue(config.is_file())
            self.assertEqual(config.stat().st_mode & 0o777, 0o600)
            self.assertEqual(list(config.parent.glob("config.toml.bak-*")), [])
            parsed = tomllib.loads(config.read_text())
            self.assertEqual(parsed["default_permissions"], "mark")
            self.assertEqual(parsed["permissions"]["mark"], PROFILE_MARK)
            self.assertEqual(parsed["memories"], PROFILE_MEMORIES)

    def test_existing_config_backup_mode_and_repeat(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            config = home / ".codex/config.toml"
            config.parent.mkdir()
            original = (
                'model = "gpt-6-sol"\n[tui]\nscreen_reader_detection_done = true\n'
            )
            config.write_text(original)
            config.chmod(0o640)
            _, output = install(home)
            backups = list(config.parent.glob("config.toml.bak-*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(
                output, f"Backup: {backups[0]}\n" + configured_line(config)
            )
            self.assertRegex(
                backups[0].name, r"^config\.toml\.bak-[0-9]{8}-[0-9]{6}-[0-9]{6}$"
            )
            self.assertEqual(backups[0].read_bytes(), original.encode())
            self.assertEqual(config.stat().st_mode & 0o777, 0o640)
            self.assertEqual(set(config.parent.iterdir()), {config, backups[0]})
            parsed = tomllib.loads(config.read_text())
            self.assertEqual(parsed["model"], "gpt-6-sol")
            self.assertTrue(parsed["tui"]["screen_reader_detection_done"])
            before = config.read_bytes()
            _, output = install(home)
            self.assertEqual(output, ok_line(config))
            self.assertEqual(config.read_bytes(), before)
            self.assertEqual(list(config.parent.glob("config.toml.bak-*")), backups)

    def test_absent_profile_does_not_write_config(self):
        for existing in (False, True):
            with (
                self.subTest(existing=existing),
                tempfile.TemporaryDirectory() as directory,
            ):
                home = Path(directory)
                config = home / ".codex/config.toml"
                if existing:
                    config.parent.mkdir()
                    config.write_text('model = "gpt-6-sol"\n')
                    before = config.read_bytes()
                result, output = install(home, home / "absent.toml")
                self.assertIsNone(result)
                self.assertEqual(output, "")
                if existing:
                    self.assertEqual(config.read_bytes(), before)
                else:
                    self.assertFalse(config.exists())

    def test_symlinked_config_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            config = home / ".codex/config.toml"
            config.parent.mkdir()
            target = home / "target.toml"
            target.write_text('model = "gpt-6-sol"\n')
            before = target.read_bytes()
            config.symlink_to(target)
            with self.assertRaisesRegex(
                ValueError,
                f"^Refusing to merge into symlinked config: {re.escape(str(config))}$",
            ):
                install(home)
            self.assertTrue(config.is_symlink())
            self.assertEqual(target.read_bytes(), before)

    def test_each_outdated_condition_triggers_rewrite(self):
        changes = (
            (
                'default_permissions = "mark"',
                'default_permissions = ":danger-full-access"',
            ),
            ('"~/.cache" = "write"', '"~/.cache" = "read"'),
            ("use_memories = true", "use_memories = false"),
        )
        for current, outdated in changes:
            with (
                self.subTest(outdated=outdated),
                tempfile.TemporaryDirectory() as directory,
            ):
                home = Path(directory)
                config = home / ".codex/config.toml"
                install(home)
                original = config.read_text()
                self.assertIn(current, original)
                config.write_text(original.replace(current, outdated, 1))
                _, output = install(home)
                backups = list(config.parent.glob("config.toml.bak-*"))
                self.assertEqual(len(backups), 1)
                self.assertEqual(
                    output, f"Backup: {backups[0]}\n" + configured_line(config)
                )
                parsed = tomllib.loads(config.read_text())
                self.assertEqual(parsed["default_permissions"], "mark")
                self.assertEqual(parsed["permissions"]["mark"], PROFILE_MARK)
                self.assertEqual(profile_memories_in(parsed), PROFILE_MEMORIES)

    def test_install_creates_missing_parent_folders(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "new/home"
            config = home / ".codex/config.toml"
            _, output = install(home)
            self.assertEqual(output, configured_line(config))
            self.assertTrue(config.is_file())

    def test_merge_rejects_invalid_profile(self):
        profile = (ROOT / "mark.config.toml").read_text()
        with self.assertRaisesRegex(
            ValueError, "^mark.config.toml must select the mark permission profile$"
        ):
            merge_config.merged_config(
                "",
                profile.replace(
                    'default_permissions = "mark"',
                    'default_permissions = "workspace"',
                    1,
                ),
            )
        with self.assertRaisesRegex(
            ValueError,
            "^mark.config.toml must set generate_memories and use_memories to true or false$",
        ):
            merge_config.merged_config(
                "", profile.replace("generate_memories = true\n", "", 1)
            )

    def test_merge_empty_base_layout(self):
        profile = (ROOT / "mark.config.toml").read_text()
        result = merge_config.merged_config("", profile)
        permission_tables = profile[profile.index("[permissions.mark]") :].split(
            "[memories]", 1
        )[0]
        self.assertTrue(
            result.startswith(
                'default_permissions = "mark"\n'
                "background_terminal_max_timeout = 3600000\n\n"
            )
        )
        self.assertTrue(result.endswith(permission_tables.rstrip() + "\n"))
        parsed = tomllib.loads(result)
        self.assertEqual(parsed["memories"], PROFILE_MEMORIES)

    def test_install_rebuilds_missing_profile_tables(self):
        for initial in ('default_permissions = ":danger-full-access"\n', None):
            with (
                self.subTest(initial=initial),
                tempfile.TemporaryDirectory() as directory,
            ):
                home = Path(directory)
                config = home / ".codex/config.toml"
                if initial is None:
                    install(home)
                    text = config.read_text()
                    initial = (
                        text[: text.index("[memories]")]
                        + text[text.index("[permissions.mark]") :]
                    )
                else:
                    config.parent.mkdir()
                config.write_text(initial)
                _, output = install(home)
                backups = list(config.parent.glob("config.toml.bak-*"))
                self.assertEqual(len(backups), 1)
                self.assertEqual(
                    output, f"Backup: {backups[0]}\n" + configured_line(config)
                )
                parsed = tomllib.loads(config.read_text())
                self.assertEqual(parsed["default_permissions"], "mark")
                self.assertEqual(parsed["permissions"]["mark"], PROFILE_MARK)
                self.assertEqual(parsed["memories"], PROFILE_MEMORIES)

    def test_backup_stamp_uses_utc_even_when_local_zone_differs(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            config = home / ".codex/config.toml"
            config.parent.mkdir()
            config.write_text('model = "gpt-6-sol"\n')
            try:
                with patch.dict(os.environ, {"TZ": "EST5"}):
                    time.tzset()
                    before = datetime.now(timezone.utc)
                    _, output = install(home)
                    after = datetime.now(timezone.utc)
            finally:
                time.tzset()
            backups = list(config.parent.glob("config.toml.bak-*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(
                output, f"Backup: {backups[0]}\n" + configured_line(config)
            )
            match = re.fullmatch(
                r"config\.toml\.bak-([0-9]{8}-[0-9]{6}-[0-9]{6})",
                backups[0].name,
            )
            self.assertIsNotNone(match)
            stamp = datetime.strptime(match.group(1), "%Y%m%d-%H%M%S-%f").replace(
                tzinfo=timezone.utc
            )
            self.assertLessEqual(before, stamp)
            self.assertLessEqual(stamp, after)

    def test_merge_rejects_profile_without_memories_table(self):
        profile = (ROOT / "mark.config.toml").read_text().split("[memories]", 1)[0]
        with self.assertRaisesRegex(
            ValueError,
            "^mark.config.toml must set generate_memories and use_memories to true or false$",
        ):
            merge_config.merged_config("", profile)

    def test_merge_preserves_settings_around_mark_sections(self):
        cases = (
            (
                '[permissions.mark.filesystem]\nnote = """\nold\n"""\n'
                + "[tui]\nscreen_reader_detection_done = true\n",
                lambda parsed: self.assertTrue(
                    parsed["tui"]["screen_reader_detection_done"]
                ),
            ),
            (
                '[permissions.mark.network] # was = """\nenabled = false\n'
                + "[tui]\nscreen_reader_detection_done = true\n",
                lambda parsed: self.assertTrue(
                    parsed["tui"]["screen_reader_detection_done"]
                ),
            ),
            (
                '  # note = """\ndefault_permissions = ":workspace"\n',
                lambda parsed: self.assertEqual(parsed["default_permissions"], "mark"),
            ),
            (
                '  # note = 1\nmodel = "gpt-6-sol"\n',
                lambda parsed: self.assertEqual(parsed["model"], "gpt-6-sol"),
            ),
            (
                'permissions.mark.extends = ":read-only"\nmodel = "gpt-6-sol"\n',
                lambda parsed: self.assertEqual(parsed["model"], "gpt-6-sol"),
            ),
            (
                'memories.use_memories = false\nmodel = "gpt-6-sol"\n',
                lambda parsed: self.assertEqual(parsed["model"], "gpt-6-sol"),
            ),
            (
                'permissions = { other = { extends = ":workspace" } }\n'
                + 'model = "gpt-6-sol"\n',
                lambda parsed: (
                    self.assertEqual(parsed["model"], "gpt-6-sol"),
                    self.assertEqual(
                        parsed["permissions"]["other"]["extends"], ":workspace"
                    ),
                ),
            ),
            (
                'permissions = { other = { extends = ":workspace", description = "kept" } }\n',
                lambda parsed: self.assertEqual(
                    parsed["permissions"]["other"],
                    {"extends": ":workspace", "description": "kept"},
                ),
            ),
        )
        profile = (ROOT / "mark.config.toml").read_text()
        for base, check in cases:
            with self.subTest(base=base):
                result = merge_config.merged_config(base, profile)
                parsed = tomllib.loads(result)
                self.assertEqual(parsed["permissions"]["mark"], PROFILE_MARK)
                check(parsed)

    def test_merge_preserves_machine_text_and_extra_memories(self):
        profile = (ROOT / "mark.config.toml").read_text()
        cases = (
            ('\tmodel = "gpt-6-sol"\n', '\tmodel = "gpt-6-sol"\n', "gpt-6-sol"),
            ("X = 1\n", "X = 1\n", 1),
        )
        for base, retained, value in cases:
            with self.subTest(base=base):
                result = merge_config.merged_config(base, profile)
                self.assertIn(retained, result)
                parsed = tomllib.loads(result)
                self.assertEqual(
                    parsed["model" if isinstance(value, str) else "X"], value
                )
        base = "memories = { max_unused_days = 45, min_rollout_idle_hours = 6 }\n"
        result = merge_config.merged_config(base, profile)
        parsed = tomllib.loads(result)
        self.assertEqual(profile_memories_in(parsed), PROFILE_MEMORIES)
        self.assertEqual(parsed["memories"]["max_unused_days"], 45)
        self.assertEqual(parsed["memories"]["min_rollout_idle_hours"], 6)

    def test_merge_handles_profile_comments_containing_table_names(self):
        profile = (ROOT / "mark.config.toml").read_text()
        marked = profile.replace(
            "[permissions.mark.network]\n",
            "[permissions.mark.network]\n# copied from [permissions.mark]\n",
            1,
        )
        parsed = tomllib.loads(merge_config.merged_config("", marked))
        self.assertEqual(
            parsed["permissions"]["mark"], tomllib.loads(marked)["permissions"]["mark"]
        )
        remembered = profile.replace(
            "[memories]\n", "[memories]\n# keys under [memories] are copied\n", 1
        )
        parsed = tomllib.loads(merge_config.merged_config("", remembered))
        self.assertEqual(parsed["memories"], tomllib.loads(remembered)["memories"])

    def test_profile_tables_are_the_sandbox(self):
        mark = tomllib.loads((ROOT / "mark.config.toml").read_text())["permissions"][
            "mark"
        ]
        self.assertEqual(set(mark), {"description", "filesystem", "network"})
        self.assertEqual(
            mark["description"],
            "Every Codex run: reads only the named folders, writes only to the workspace, its git folder and named folders; everything else in the home folder is closed.",
        )
        self.assertEqual(
            mark["filesystem"],
            {
                ":minimal": "read",
                ":tmpdir": "write",
                ":slash_tmp": "write",
                "~/.codex": "read",
                "~/.openrig": "read",
                "~/.local/bin": "read",
                "~/go/bin": "read",
                "~/.cargo/bin": "read",
                "~/.rustup": "read",
                "~/.local/lib": "read",
                "~/.local/share/uv/python": "read",
                "~/.local/share/builder-podman": "read",
                "~/.npm-global": "read",
                "~/.gitconfig": "read",
                "~/.config/git": "read",
                "~/.config/lumen": "read",
                "~/go/pkg": "read",
                "~/.local/share/uv/tools": "read",
                "~/.local/share/mmdc-obsidian": "read",
                "~/.agents": "read",
                "~/.claude/skills": "read",
                "~/.claude/hooks": "read",
                "~/.claude/settings.json": "read",
                "~/.ansible": "read",
                "~/Documents": "read",
                "/dev/shm": "write",
                "~/.cache": "write",
                "~/.npm": "write",
                "~/.ansible/tmp": "write",
                "~/Documents/Second_Brain": "write",
                "~/.codex/auth.json": "deny",
                "~/.codex/.credentials.json": "deny",
                "~/.openrig/secrets": "deny",
                "~/.openrig/private": "deny",
                "~/.openrig/activity-hook-token": "deny",
                "~/.openrig/activity-endpoint.json": "deny",
                "~/.ansible/galaxy_token": "deny",
                "~/Documents/lockbox": "deny",
                "/tmp/tmux-1000": "deny",
                "~/.claude/.credentials.json": "deny",
                "~/.var/app": "deny",
                "~/.config/google-chrome": "deny",
                "~/.config/chromium": "deny",
                "~/.config/BraveSoftware": "deny",
                "~/.mozilla": "deny",
                "~/.config/Bitwarden CLI": "deny",
                "~/.npmrc": "deny",
                "~/.config/herdr": "deny",
                "/home": "deny",
                "/run/host": "deny",
                "/run/user/1000": "deny",
                "~/.ssh": "deny",
                "~/.gnupg": "deny",
                "~/.pki": "deny",
                "~/.local/share/kwalletd": "deny",
                "~/.kimi-code": "deny",
                "~/.claude.json": "deny",
                "~/.claude/backups": "deny",
                "~/.claude/projects": "deny",
                "~/.claude/sessions": "deny",
                "~/.config/kdeconnect": "deny",
                "~/.config/microsoft-edge": "deny",
                "~/.config/vivaldi": "deny",
                "~/.config/opera": "deny",
                "~/.local/share/uv/credentials": "deny",
                "~/.bash_history": "deny",
                ":workspace_roots": {".": "write", ".git": "write"},
            },
        )
        self.assertEqual(mark["network"], {"enabled": True})

    def test_install_replaces_old_full_access_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            config = home / ".codex/config.toml"
            config.parent.mkdir()
            original = (
                'default_permissions = ":danger-full-access"\n'
                'model = "gpt-test"\n\n'
                '[permissions.mark]\nextends = ":workspace"\n\n'
                "[permissions.mark.workspace_roots]\n"
                '"~/Documents/Second_Brain/10_Projects" = true\n\n'
                '[permissions.other]\nextends = ":read-only"\n'
            )
            config.write_text(original)
            _, output = install(home)
            backups = list(config.parent.glob("config.toml.bak-*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), original.encode())
            self.assertEqual(
                output, f"Backup: {backups[0]}\n" + configured_line(config)
            )
            parsed = tomllib.loads(config.read_text())
            self.assertEqual(parsed["default_permissions"], "mark")
            self.assertEqual(parsed["permissions"]["mark"], PROFILE_MARK)
            self.assertEqual(parsed["permissions"]["other"], {"extends": ":read-only"})
            self.assertEqual(parsed["model"], "gpt-test")


if __name__ == "__main__":
    unittest.main()
