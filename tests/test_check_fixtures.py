"""The ``hilt_check`` fixtures under every rule at once, as the CLI runs them.

Each rule's own test selects that rule alone, which cannot show a rule that fell silent
when the suite shape changed: the other nineteen would still pass. These tests run the
whole catalogue, so a seed that stops firing, or a second finding on a line that should
carry one, changes a count here.

The probes at the bottom start from the clean fixture and change one claim, because a
seeded fixture proves a rule fires on the seed and nothing about the spelling beside it.
"""

import io
import json
from collections import Counter
from pathlib import Path

from hilt_check import RuleRegistry
from hilt_check.cli import EXIT_CLEAN, EXIT_VIOLATIONS, HiltCheckCommand
from hilt_check.lsp import HiltLsp

_FIXTURES = Path(__file__).parent / "fixtures" / "hilt_check"
_CLEAN = _FIXTURES / "clean_suite.py"
_CLEAN_CLAIM = "async def _temperature(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:"
_CLEAN_PREDICATE = 'if ctx["reading_c"] <= self._limit_c:'


def _reported_codes(*paths: Path) -> tuple[int, list[str]]:
    out = io.StringIO()
    status = HiltCheckCommand(stdout=out, stderr=io.StringIO()).run(
        ["--format", "json", *(str(path) for path in paths)]
    )
    return status, [violation["code"] for violation in json.loads(out.getvalue())["violations"]]


def _clean_suite_with(tmp_path: Path, replacements: dict[str, str]) -> Path:
    source = _CLEAN.read_text()
    for old, new in replacements.items():
        assert source.count(old) == 1, f"the clean fixture no longer has exactly one {old!r}"
        source = source.replace(old, new)
    edited = tmp_path / "edited_suite.py"
    edited.write_text(source)
    return edited


class TestSeededFixtures:
    def test_every_rule_reports_its_one_seed_and_nothing_else(self) -> None:
        status, codes = _reported_codes(
            _FIXTURES / "seeded_suite.py", _FIXTURES / "seeded_seams.py"
        )

        assert status == EXIT_VIOLATIONS
        assert Counter(codes) == dict.fromkeys(RuleRegistry.discover().codes(), 1)


class TestCleanFixture:
    def test_the_whole_catalogue_reports_nothing(self) -> None:
        assert _reported_codes(_CLEAN) == (EXIT_CLEAN, [])

    def test_a_read_of_the_retired_attribute_is_reported_though_setup_provides_the_key(
        self, tmp_path: Path
    ) -> None:
        retired_read = {_CLEAN_PREDICATE: 'if utils.ctx["reading_c"] <= self._limit_c:'}

        edited = _clean_suite_with(tmp_path, retired_read)

        assert _reported_codes(edited) == (EXIT_VIOLATIONS, ["hilt/retired-names"])

    def test_an_unprovided_key_is_reported_whatever_the_services_parameter_is_called(
        self, tmp_path: Path
    ) -> None:
        unprovided_read = {_CLEAN_PREDICATE: 'if ctx["unprovided"] <= self._limit_c:'}
        renamed_and_quoted = {
            _CLEAN_CLAIM: (
                "async def _temperature("
                'self, ctx: dict[str, Any], services: "TestUtils") -> Verdict:'
            )
        }

        as_written = _reported_codes(_clean_suite_with(tmp_path, unprovided_read))
        renamed = _reported_codes(_clean_suite_with(tmp_path, unprovided_read | renamed_and_quoted))

        assert as_written == (EXIT_VIOLATIONS, ["hilt/ctx-provenance"])
        assert renamed == as_written

    def test_a_static_leaf_reports_a_missing_key_and_a_provided_key_stays_clean(
        self, tmp_path: Path
    ) -> None:
        signature = {
            _CLEAN_CLAIM: (
                "@staticmethod\n"
                "    async def _temperature("
                'ctx: dict[str, Any], services: "TestUtils") -> Verdict:'
            )
        }
        missing = _clean_suite_with(
            tmp_path, signature | {_CLEAN_PREDICATE: 'if ctx["missing"] <= self._limit_c:'}
        )
        provided_dir = tmp_path / "provided"
        provided_dir.mkdir()
        provided = _clean_suite_with(provided_dir, signature)

        _assert_cli_matches_editor(missing, ["hilt/ctx-provenance"])
        _assert_cli_matches_editor(provided, [])

    def test_a_classmethod_leaf_keeps_cls_and_still_reads_ctx(self, tmp_path: Path) -> None:
        signature = {
            _CLEAN_CLAIM: (
                "@classmethod\n"
                "    async def _temperature("
                'cls, ctx: dict[str, Any], services: "TestUtils") -> Verdict:'
            )
        }
        missing = _clean_suite_with(
            tmp_path, signature | {_CLEAN_PREDICATE: 'if ctx["missing"] <= self._limit_c:'}
        )
        provided_dir = tmp_path / "provided"
        provided_dir.mkdir()
        provided = _clean_suite_with(provided_dir, signature)

        _assert_cli_matches_editor(missing, ["hilt/ctx-provenance"])
        _assert_cli_matches_editor(provided, [])

    def test_an_author_argument_is_not_ctx_and_the_claim_beside_it_still_is(
        self, tmp_path: Path
    ) -> None:
        edited = _clean_suite_with(
            tmp_path,
            {
                'self.test("temperature", self._temperature),': (
                    'self.test("temperature", self._temperature, judge=self._below),'
                ),
                _CLEAN_CLAIM: (
                    "async def _temperature("
                    "self, ctx: dict[str, Any], utils: TestUtils, *, judge: object) -> Verdict:"
                ),
                _CLEAN_PREDICATE: (
                    'if judge({"observed": ctx["reading_c"]}, self._limit_c) '
                    'and ctx["missing"] <= self._limit_c:'
                ),
                "    async def _limit_declared(": (
                    "    def _below(self, sample: dict[str, float], limit: float) -> bool:\n"
                    '        return sample["observed"] <= limit\n'
                    "\n"
                    "    async def _limit_declared("
                ),
            },
        )

        violations = _assert_cli_matches_editor(edited, ["hilt/ctx-provenance"])

        assert "missing" in str(violations[0]["message"])
        assert "observed" not in str(violations[0]["message"])

    def test_an_fn_keyword_on_test_is_an_author_argument(self, tmp_path: Path) -> None:
        edited = _clean_suite_with(
            tmp_path,
            {
                'self.test("temperature", self._temperature),': (
                    'self.test("temperature", self._temperature, fn=self._below),'
                ),
                _CLEAN_CLAIM: (
                    "async def _temperature("
                    "self, ctx: dict[str, Any], utils: TestUtils, *, fn: object) -> Verdict:"
                ),
                _CLEAN_PREDICATE: (
                    'if fn({"observed": ctx["reading_c"]}, self._limit_c) '
                    'and ctx["missing"] <= self._limit_c:'
                ),
                "    async def _limit_declared(": (
                    "    def _below(self, sample: dict[str, float], limit: float) -> bool:\n"
                    '        return sample["observed"] <= limit\n'
                    "\n"
                    "    async def _limit_declared("
                ),
            },
        )

        violations = _assert_cli_matches_editor(edited, ["hilt/ctx-provenance"])

        assert "missing" in str(violations[0]["message"])
        assert "observed" not in str(violations[0]["message"])

    def test_a_staticmethod_claim_another_class_registers_reports_its_missing_key(
        self, tmp_path: Path
    ) -> None:
        source = '''\
"""A static claim registered from another class."""

from typing import Any

from hilt import PASS, TestComponent, TestFailure, TestUtils, Verdict


class Blade(TestComponent):
    """The claim lives here. Rack registers it, so this class never names it."""

    def __init__(self, *, name: str) -> None:
        super().__init__(name=name)

    async def configure(self, utils: TestUtils) -> dict[str, Any]:
        return {"reading_c": 40.0}

    @staticmethod
    async def _temperature(ctx: dict[str, Any], utils: TestUtils) -> Verdict:
        if ctx["missing"] <= 70:
            return PASS
        raise TestFailure("over limit", "<= 70", "hot")


class Rack(TestComponent):
    """Registers Blade's static claim and does not define one of its own."""

    def __init__(self, *, name: str) -> None:
        super().__init__(name=name)
        self._blade = Blade(name="blade")

    async def configure(self, utils: TestUtils) -> dict[str, Any]:
        return {"reading_c": 40.0}

    def build_suite(self) -> TestComponent:
        return self.test("temperature", self._blade._temperature)
'''
        path = tmp_path / "cross_class.py"
        path.write_text(source)

        violations = _assert_cli_matches_editor(path, ["hilt/ctx-provenance"])

        assert "missing" in str(violations[0]["message"])


def _assert_cli_matches_editor(path: Path, codes: list[str]) -> list[dict[str, object]]:
    """The CLI and the editor report ``codes``, at the same character."""
    out = io.StringIO()
    status = HiltCheckCommand(stdout=out, stderr=io.StringIO()).run(["--format", "json", str(path)])
    payload = json.loads(out.getvalue())
    violations = payload["violations"]
    diagnostics = HiltLsp().diagnostics(path, path.read_text(encoding="utf-8"))

    assert status == (EXIT_CLEAN if not codes else EXIT_VIOLATIONS)
    assert [violation["code"] for violation in violations] == codes
    editor = [(item.code, item.start_line, item.start_character) for item in diagnostics]
    cli = [
        (violation["code"], violation["line"] - 1, violation["column"] - 1)
        for violation in violations
    ]
    assert editor == cli
    return violations
