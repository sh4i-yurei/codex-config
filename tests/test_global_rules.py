"""Check the instructions loaded as Codex's global rules."""

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / "global-rules.md"
BUILD_SKILL = ROOT / "skills" / "build-from-spec" / "SKILL.md"


class GlobalRulesTests(unittest.TestCase):
    def test_handoff_response_replies_to_live_sender(self):
        text = RULES.read_text()
        sentence = (
            "After writing the Response to a handoff and setting its `state:`, "
            "stop: never run `handoff_send.py reply` or any other command that reaches "
            "another session, because the sandbox denies herdr's socket and the requesting "
            "seat delivers the reply. In a git worktree, Codex commits only when it was "
            'started with `--add-dir "$(git rev-parse --absolute-git-dir)" --add-dir '
            '"$(git rev-parse --path-format=absolute --git-common-dir)"`; if a commit '
            "fails with `Read-only file system` on `index.lock`, stop and report that those "
            "two flags were missing."
        )
        paragraphs = [
            " ".join(paragraph.splitlines())
            for paragraph in text.split("\n\n")
            if paragraph.startswith("Handoffs to and from Claude are notes in")
        ]
        self.assertEqual(
            paragraphs,
            [
                "Handoffs to and from Claude are notes in "
                "`~/Documents/Second_Brain/05_Agents/handoffs/`: goals, review "
                'requests and their verdicts, "resume" messages and status reports. '
                "The rules are in `05_Agents/README.md`, and you may always "
                "create and edit handoffs there. Create no other files outside "
                "the repository's own work without Mark's approval: no goal, "
                "handoff, review, schema or output files in `~/.local/state` "
                "or anywhere else. " + sentence
            ],
        )
        self.assertEqual(" ".join(text.splitlines()).count(sentence), 1)
        self.assertNotIn("handoff_send.py reply <file>", text)

    def efficiency_section(self):
        text = RULES.read_text()
        heading = "## 11. Working efficiently"
        marker = "<!-- context7 -->"
        self.assertEqual(text.count(heading), 1)
        self.assertLess(
            text.index("## 10. Designing code and estimating work"), text.index(heading)
        )
        self.assertLess(text.index(heading), text.index(marker))
        return text[text.index(heading) : text.index(marker)].strip()

    def test_efficiency_section_follows_design_and_precedes_context7(self):
        self.efficiency_section()

    def test_efficiency_section_carries_every_rule(self):
        prose = " ".join(self.efficiency_section().split())
        for phrase in (
            "resends the whole conversation",
            "never the design of the code",
            "60_Operational_Manual/68_Dev_Workflow/codex-build-loop.md",
            "Never wait in a loop.",
            "make one empty `write_stdin` with `yield_time_ms` 3600000",
            "inside the cell in code mode",
            "one `wait` on it with 3600000",
            "send Ctrl-C through `write_stdin`, report and stop",
            "Never wait on a server.",
            "one patch per change",
            "Do not run a formatter yourself on Python, Rust or Go files",
            "Unable to format",
            "the repository's own formatting instructions",
            "quiet flags, tail, grep for failures",
            "rg -n",
            "Never cat a whole vault note.",
            "date",
            "70_Research/_lookups",
            "never delete or edit them",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, prose)
        self.assertNotIn("time limit long enough to finish in one call", prose)

    def test_efficiency_section_stays_concise(self):
        self.assertLessEqual(len(self.efficiency_section().splitlines()), 20)

    def test_build_skill_reviews_item_once(self):
        prose = " ".join(BUILD_SKILL.read_text().split())
        self.assertIn(
            "Test and review the item once against its *done when* condition, when it is built, rather than after each step.",
            prose,
        )
        self.assertNotIn("each step against its completion condition", prose)

    def test_build_skill_handoff_excludes_self_review(self):
        text = BUILD_SKILL.read_text()
        prose = " ".join(text.split())
        self.assertNotIn("codex review", text)
        self.assertIn(
            "At handoff, give the branch and its commits when commits were authorized, the repository checks and their real output, and the current session transcript path under `~/.codex/sessions/`.",
            prose,
        )

    def test_build_skill_does_not_duplicate_efficiency_rules(self):
        text = BUILD_SKILL.read_text()
        for phrase in (
            "Never wait in a loop",
            "one patch per change",
            "rg -n",
            "70_Research/_lookups",
        ):
            with self.subTest(phrase=phrase):
                self.assertNotIn(phrase, text)

    def build_handoffs_section(self):
        text = BUILD_SKILL.read_text()
        match = re.search(
            r"^## Build handoffs\n(?P<body>.*?)(?=^## |\Z)",
            text,
            re.MULTILINE | re.DOTALL,
        )
        self.assertIsNotNone(match)
        return " ".join(match.group("body").split())

    def test_build_handoff_session_selection(self):
        prose = self.build_handoffs_section()
        for phrase in (
            'Response has no "Round" line is a build session',
            'Response ends with "Round <N>: changes required" is a fix session',
            "only that round's blocking findings",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, prose)

    def test_build_handoff_tests_first(self):
        prose = self.build_handoffs_section()
        for phrase in (
            "Follow the tests-first and existing-behaviour rules in global-rules.md",
            "Keep the actual failing assertions in the buildlog",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, prose)
        self.assertNotIn("proves itself by killing mutants", prose)

    def test_build_handoff_project_note_override(self):
        prose = self.build_handoffs_section()
        for phrase in (
            "replaces the first section's project-note steps",
            "Do not tick the Next item or rewrite Where it stands",
            "Claude does both after review",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, prose)

    def test_build_handoff_existing_code_tests(self):
        prose = self.build_handoffs_section()
        for phrase in (
            "Tests of existing code describe what it does today, with exact values",
            "behaviour that looks wrong goes in the project note's Open questions with evidence",
            "never change that behaviour",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, prose)

    def test_build_handoff_network_and_check_order(self):
        prose = self.build_handoffs_section()
        for phrase in (
            "Make live network requests only when the done-when requires one",
            "While building, run only the tests that cover the change",
            "run the full check once before the done-when, then the done-when itself",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, prose)

    def test_build_handoff_fix_session_steps(self):
        prose = self.build_handoffs_section()
        for phrase in (
            "read that round's review note",
            "fix every blocking finding",
            "after each fix run its covering tests and record Saw/Cause/Fix",
            "run the full check once, then the rehearsal gate",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, prose)

    def test_build_handoff_driver_and_interface_steps(self):
        prose = self.build_handoffs_section()
        for phrase in (
            "create the interface first when tests need it",
            "first failure is an assertion",
            "In keepbreathing-infra, don't run driver jobs: they need a host bridge the sandbox denies, so the owner seat runs the affected jobs after your commit.",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, prose)

    def test_build_handoff_vault_status_and_end(self):
        prose = self.build_handoffs_section()
        for phrase in (
            "Never change the project note's status or move it",
            "End the session after writing the Response",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, prose)

    def test_build_handoff_sentence_wrap(self):
        self.assertNotIn("run a\nreview", BUILD_SKILL.read_text())

    def test_build_handoff_commit_and_review_gate(self):
        prose = self.build_handoffs_section()
        for phrase in (
            "CI rehearsal the handoff names passes on that commit",
            "Never push, wait for CI or run a review",
            "Claude reviews the local commit, pushes and opens the pull request",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, prose)

    def test_build_handoff_repeated_cause_stops(self):
        prose = self.build_handoffs_section()
        for phrase in (
            "same cause as an earlier failure in the item",
            "do not patch it a second time",
            "project note's Open questions",
            "stop the item",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, prose)

    def test_build_handoff_has_no_mutation_step(self):
        prose = self.build_handoffs_section()
        for phrase in (
            "Run mutation on",
            "mutmut run",
            "--max-children",
            "at most 10 workers",
            "mutation-evidence and survivor rules",
        ):
            with self.subTest(absent=phrase):
                self.assertNotIn(phrase, prose)

    def test_build_handoff_response_and_claude_boundary(self):
        prose = self.build_handoffs_section()
        for phrase in (
            "commit SHA",
            "full check output",
            "rehearsal output",
            "handoff stays open",
            "Next item unticked for Claude",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, prose)
        for phrase in ("mutation counts", "each survivor with its reason"):
            with self.subTest(absent=phrase):
                self.assertNotIn(phrase, prose)

    def test_build_handoff_vault_boundary(self):
        prose = self.build_handoffs_section()
        for phrase in (
            "project note's Open questions",
            "its buildlog",
            "handoff's Response",
            "never delete anything in the vault",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, prose)

    def test_build_handoff_global_sentence_not_copied(self):
        rules = re.split(r"(?<=[.!?])\s+", " ".join(RULES.read_text().split()))
        skill = " ".join(BUILD_SKILL.read_text().split())
        for sentence in rules:
            words = sentence.split()
            for start in range(len(words) - 7):
                with self.subTest(words=words[start : start + 8]):
                    self.assertNotIn(" ".join(words[start : start + 8]), skill)

    def test_build_handoff_skill_stays_short(self):
        self.assertLessEqual(len(BUILD_SKILL.read_text().splitlines()), 80)

    def checking_work_section(self):
        text = RULES.read_text()
        match = re.search(
            r"^## 7\. Checking work\n(?P<body>.*?)(?=^## |\Z)",
            text,
            re.MULTILINE | re.DOTALL,
        )
        self.assertIsNotNone(match)
        return match.group("body").strip()

    def test_checking_work_stays_concise(self):
        self.assertLessEqual(len(self.checking_work_section().splitlines()), 20)

    def test_checking_work_carries_decision_17(self):
        prose = " ".join(self.checking_work_section().split()).lower()
        for phrase in (
            "correct comes before fast",
            "slow is smooth, and smooth is fast",
            "searched without filters",
            "summary",
            "unchecked",
            "only the question",
            "slow down further",
            "decision 17",
            "the operating model wins",
            "vault system decision 20",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, prose)

    def test_checking_work_keeps_existing_guards(self):
        prose = " ".join(self.checking_work_section().split())
        for phrase in (
            "Never declare work complete without evidence.",
            "Keep planned and deployed state distinct.",
            "production contact-form tests send real mail and require deliberate authorization.",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, prose)

    def test_roles_section_points_to_operating_model(self):
        text = RULES.read_text()
        match = re.search(
            r"^## 1\. Roles and workflow\n(?P<body>.*?)(?=^## |\Z)",
            text,
            re.MULTILINE | re.DOTALL,
        )
        self.assertIsNotNone(match)
        body = match.group("body")
        with self.subTest(case="path"):
            self.assertIn(
                "~/Documents/Second_Brain/10_Projects/Operating model.md", body
            )
        for phrase in (
            "starting new work",
            "where a decision belongs",
            "two notes disagree",
            "new kind of work",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, body)

    def test_operating_model_is_named_once(self):
        text = RULES.read_text()
        self.assertEqual(text.count("Operating model.md"), 1)

    def test_operating_model_decisions_are_not_copied(self):
        text = RULES.read_text()
        for title in (
            "Workflows are global",
            "An agent owns what it creates",
            "Build effort is never a reason for a design",
        ):
            with self.subTest(title=title):
                self.assertNotIn(title, text)

    def test_building_from_a_handoff_covers_the_required_contract(self):
        text = RULES.read_text()
        match = re.search(
            r"^## Building from a handoff\n(?P<body>.*?)(?=^## |\Z)",
            text,
            re.MULTILINE | re.DOTALL,
        )
        self.assertIsNotNone(match)
        body = match.group("body").strip()
        self.assertLessEqual(len(body.splitlines()), 25)
        for expected in (
            "repository's `AGENTS.md` and `ARCHITECTURE.md`",
            "what each piece must not do",
            "Open questions and stop",
            "dependency, tool or pattern the handoff doesn't name",
            "shared interface",
            "test case",
            "API, flag, configuration key and import",
            "lookup.py",
            "tests from the handoff's cases first",
            "failing on an assertion",
            "existing behaviour",
            "killing mutants",
            "decision 11",
            "only when the change touches Python source and the repository's CI doesn't mutate",
            "Workflow upkeep decision 105",
            "Workflow engine decision 53",
            "the slice's spec says which case applies",
            "Where CI doesn't mutate, run it once on the changed code",
            'read the section "Mutation" of `~/Documents/Second_Brain/60_Operational_Manual/68_Dev_Workflow/codex-build-loop.md`',
            "Where CI mutates, CI's mutation run after the push is the only one and gates the merge",
            "review note lists surviving mutants",
            "Never weaken a test",
            "behaviour, not implementation",
            "no test of behaviour can kill it",
            "only a test pinning an internal detail could kill",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, body)
        for absent in (
            "killing mutants of the code it covers",
            "Mutation evidence counts only",
            "cache invalidation",
            "never timestamps",
            "never run mutation yourself",
            "Claude's mutation run",
            "Before handing off, run mutation once on the changed code",
            "--max-children",
            "six workers",
            "pgrep",
        ):
            with self.subTest(absent=absent):
                self.assertNotIn(absent, body)

    def test_build_handoff_stops_on_repository_or_run_contradictions(self):
        text = RULES.read_text()
        match = re.search(
            r"^## Building from a handoff\n(?P<body>.*?)(?=^## |\Z)",
            text,
            re.MULTILINE | re.DOTALL,
        )
        self.assertIsNotNone(match)
        body = match.group("body").strip()
        self.assertIn(
            "the repository or a run contradicts it or one of its FACTS", body
        )
        self.assertIn("instead of guessing or working around it", body)
        self.assertEqual(sum("contradict" in line for line in body.splitlines()), 1)
        self.assertFalse(
            any("contradict" in line for line in BUILD_SKILL.read_text().splitlines())
        )

    def test_git_section_limits_build_handoff_pushes(self):
        text = RULES.read_text()
        match = re.search(
            r"^## 6\. Git\n(?P<body>.*?)(?=^## |\Z)",
            text,
            re.MULTILINE | re.DOTALL,
        )
        self.assertIsNotNone(match)
        handoff_paragraph = next(
            paragraph
            for paragraph in match.group("body").strip().split("\n\n")
            if paragraph.startswith("A build handoff")
        )
        self.assertEqual(
            " ".join(handoff_paragraph.split()),
            "A build handoff authorizes committing to its named branch only; "
            "never push, force-push, open or edit a pull request, or merge under that handoff.",
        )
        self.assertNotIn("authorizes pushing its named branch", text)

    def test_git_section_describes_github_voice(self):
        text = RULES.read_text()
        match = re.search(
            r"^## 6\. Git\n(?P<body>.*?)(?=^## |\Z)",
            text,
            re.MULTILINE | re.DOTALL,
        )
        self.assertIsNotNone(match)
        body = " ".join(match.group("body").split())
        self.assertIn(
            "Everything written on GitHub, from commit messages and pull requests to "
            "issues and review comments, describes the change, the problem and the reason, "
            "and never refers to Mark or to any agent or AI; identifiers in the code or "
            "configuration stay.",
            body,
        )


if __name__ == "__main__":
    unittest.main()
