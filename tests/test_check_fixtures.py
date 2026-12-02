"""The ``hilt_check`` fixtures under every rule at once, as the CLI runs them.

Each rule's own test selects that rule alone, which cannot show a rule that fell silent
when the suite shape changed: the other nineteen would still pass. These tests run the
whole catalogue, so a seed that stops firing, or a second finding on a line that should
carry one, changes a count here.

The last two start from the clean fixture and change one claim, because a seeded
fixture proves a rule fires on the seed and nothing about the spelling beside it.
"""

import io
import json
from collections import Counter
from pathlib import Path

from hilt_check import RuleRegistry
from hilt_check.cli import EXIT_CLEAN, EXIT_VIOLATIONS, HiltCheckCommand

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
