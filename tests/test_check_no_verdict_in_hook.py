"""``hilt/no-verdict-in-hook``: a survey, an audit, and a run hook return no verdict.

Ty asked for the rule on !241. A verdict returned from one of these slots is never
what the author meant: a survey's is refused and only logged, an audit's fails the run
as a bug in the suite, and a ``before_each``/``after_each`` return is not read. Each
finding names its own slot, because the right shape differs by slot.
"""

import io
from pathlib import Path
from textwrap import dedent

from hilt_check import SuiteModule, Violation
from hilt_check.cli import EXIT_VIOLATIONS, HiltCheckCommand
from hilt_check.rules.no_verdict_in_hook import NoVerdictInHookRule

CODE = "hilt/no-verdict-in-hook"


def _check(source: str) -> list[Violation]:
    module = SuiteModule(Path("suite.py"), dedent(source))
    return sorted(NoVerdictInHookRule().check(module))


def _lines(source: str) -> list[int]:
    return [violation.line for violation in _check(source)]


class TestNoVerdictInHookFires:
    def test_a_survey_that_returns_pass(self) -> None:
        source = """
            class Suite(TestComponent):
                def __init__(self, *, name: str) -> None:
                    super().__init__(name=name)
                    self.use_survey(self._snapshot)

                async def _snapshot(self, utils: TestUtils) -> object:
                    return PASS
        """
        violations = _check(source)

        assert [(v.line, v.column, v.code) for v in violations] == [(8, 9, CODE)]
        assert "a survey does not return a verdict: `return PASS`" in violations[0].message
        assert "Return the observation to publish, or None" in violations[0].message

    def test_an_audit_that_returns_a_skip_or_a_pass_with_evidence(self) -> None:
        source = """
            class Suite(TestComponent):
                def __init__(self, *, name: str) -> None:
                    super().__init__(name=name)
                    self.use_audit(interval=1.0, fn=self._thermals)

                async def _thermals(self, utils: TestUtils) -> object:
                    if self._fanless:
                        return hilt.SKIPPED("no fan on this part")
                    return PASS({"inlet_c": 31.0})
        """
        violations = _check(source)

        assert [(v.line, v.column) for v in violations] == [(9, 13), (10, 9)]
        assert "`return SKIPPED` fails the run as a bug" in violations[0].message
        assert "`return PASS` fails the run as a bug" in violations[1].message
        assert all("raise TestFailure when it is not" in v.message for v in violations)

    def test_a_method_registered_both_ways_is_reported_as_the_audit(self) -> None:
        # One finding, under the registration where the mistake fails a run.
        source = """
            class Suite(TestComponent):
                def __init__(self, *, name: str) -> None:
                    super().__init__(name=name)
                    self.use_survey(self._watch)
                    self.use_audit(interval=1.0, fn=self._watch)

                async def _watch(self, utils: TestUtils) -> object:
                    return SKIPPED
        """
        violations = _check(source)

        assert _lines(source) == [9]
        assert violations[0].message.startswith("an audit does not return a verdict")

    def test_a_hook_by_name(self) -> None:
        source = """
            async def before_each(context: object) -> None:
                return SKIPPED("station is idle")

            async def after_each(context: object) -> None:
                return PASS
        """
        violations = _check(source)

        assert _lines(source) == [3, 6]
        assert all("its return is not read" in v.message for v in violations)

    def test_a_hook_passed_under_the_keyword_by_reference_or_inline(self) -> None:
        source = """
            async def mark(context: object) -> None:
                return PASS

            async def main() -> None:
                await Suite(name="rack").run(before_each=mark, after_each=lambda context: PASS)
        """
        violations = _check(source)

        assert [(v.line, v.column) for v in violations] == [(3, 5), (6, 79)]


class TestNoVerdictInHookStaysQuiet:
    def test_a_survey_that_returns_its_observation_or_nothing(self) -> None:
        source = """
            class Suite(TestComponent):
                def __init__(self, *, name: str) -> None:
                    super().__init__(name=name)
                    self.use_survey(self._snapshot)

                async def _snapshot(self, utils: TestUtils) -> object:
                    if self._quiet:
                        return None
                    return {"uptime_s": 12}
        """
        assert _lines(source) == []

    def test_an_audit_that_raises_test_failure(self) -> None:
        # Raising is how an audit fails the run. It is the shape the message asks for.
        source = """
            class Suite(TestComponent):
                def __init__(self, *, name: str) -> None:
                    super().__init__(name=name)
                    self.use_audit(interval=1.0, fn=self._thermals)

                async def _thermals(self, utils: TestUtils) -> None:
                    raise TestFailure("inlet too hot", "< 45 C", "51 C")
        """
        assert _lines(source) == []

    def test_a_test_method_and_an_unregistered_helper(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    return self.test("alive", self._alive)

                async def _alive(self, utils: TestUtils) -> Verdict:
                    if utils.ctx["up"]:
                        return PASS
                    return SKIPPED("not fitted")

                async def _helper(self, utils: TestUtils) -> Verdict:
                    return PASS
        """
        assert _lines(source) == []

    def test_a_function_nested_in_a_hook_returns_for_itself(self) -> None:
        source = """
            class Suite(TestComponent):
                def __init__(self, *, name: str) -> None:
                    super().__init__(name=name)
                    self.use_survey(self._snapshot)

                async def _snapshot(self, utils: TestUtils) -> object:
                    def verdict_word() -> object:
                        return PASS
                    return {"word": str(verdict_word())}
        """
        assert _lines(source) == []

    def test_a_hook_on_a_class_that_is_not_a_test_component(self) -> None:
        source = """
            class Recorder:
                def __init__(self) -> None:
                    self.use_survey(self._snapshot)

                def _snapshot(self) -> object:
                    return PASS
        """
        assert _lines(source) == []

    def test_cleanup_is_the_other_rules(self) -> None:
        source = """
            class Suite(TestComponent):
                async def cleanup(self, utils: TestUtils) -> None:
                    return PASS
        """
        assert _lines(source) == []


class TestNoVerdictInHookAtTheCommandLine:
    def test_seeded_fixture_is_caught_and_clean_fixture_is_not(self) -> None:
        fixtures = Path(__file__).parent / "fixtures" / "hilt_check"
        out = io.StringIO()

        status = HiltCheckCommand(stdout=out, stderr=io.StringIO()).run(
            ["--select", CODE, str(fixtures)]
        )

        assert status == EXIT_VIOLATIONS
        lines = out.getvalue().splitlines()
        assert lines[0].startswith(f"{fixtures / 'seeded_suite.py'}:132:9: {CODE} ")
        assert lines[-1] == "Found 1 violation."
