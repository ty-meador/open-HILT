"""``hilt/gated-pass``: a ``return PASS`` must sit inside a conditional branch.

The cases mirror the legacy language server's ``unconditional-pass`` suite, translated
to the Python idiom (``if`` bodies, ``elif`` chains, ``match`` arms, nested defs).
"""

import io
from pathlib import Path
from textwrap import dedent

from hilt_check import SuiteModule, Violation
from hilt_check.cli import EXIT_VIOLATIONS, HiltCheckCommand
from hilt_check.rules.gated_pass import GatedPassRule

CODE = "hilt/gated-pass"


def _check(source: str) -> list[Violation]:
    module = SuiteModule(Path("suite.py"), dedent(source))
    return sorted(GatedPassRule().check(module))


def _lines(source: str) -> list[int]:
    return [violation.line for violation in _check(source)]


class TestGatedPassFires:
    def test_bare_return_at_the_bottom_of_a_test_method(self) -> None:
        source = """
            class Suite(TestComponent):
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    return PASS
        """
        violations = _check(source)

        assert [(v.line, v.column, v.code) for v in violations] == [(4, 9, CODE)]
        assert "unconditional PASS" in violations[0].message

    def test_bare_return_after_a_guard_raise_above(self) -> None:
        source = """
            async def claim(ctx, utils):
                if ctx["exit_code"] != 0:
                    raise TestFailure("bad exit")
                if ctx["stderr"]:
                    raise TestFailure("stderr")
                return PASS
        """
        assert _lines(source) == [7]

    def test_bare_return_after_an_awaited_wait_for(self) -> None:
        source = """
            async def claim(ctx, utils):
                await utils.wait_for(lambda: True, looking_for="ready")
                return PASS
        """
        assert _lines(source) == [4]

    def test_qualified_sentinel_counts(self) -> None:
        source = """
            async def claim(ctx, utils):
                return hilt.PASS
        """
        assert _lines(source) == [3]

    def test_multiple_bare_returns_in_one_function_are_reported_separately(self) -> None:
        source = """
            async def claim(ctx, utils):
                for attempt in range(3):
                    return PASS
                while True:
                    return PASS
                try:
                    return PASS
                finally:
                    pass
        """
        assert _lines(source) == [4, 6, 8]

    def test_nested_functions_are_separate_scopes(self) -> None:
        source = """
            async def outer(ctx, utils):
                async def inner():
                    return PASS
                if ctx["ok"]:
                    return PASS
                raise TestFailure("no")
        """
        assert _lines(source) == [4]

    def test_gated_outer_does_not_launder_a_bare_inner_return(self) -> None:
        source = """
            async def outer(ctx, utils):
                if ctx["ok"]:
                    def inner():
                        return PASS
                    return PASS
                raise TestFailure("no")
        """
        assert _lines(source) == [5]


class TestGatedPassStaysQuiet:
    def test_single_line_if_body(self) -> None:
        source = """
            async def claim(ctx, utils):
                if ctx["ok"]: return PASS
                raise TestFailure("no")
        """
        assert _lines(source) == []

    def test_if_block(self) -> None:
        source = """
            async def claim(ctx, utils):
                if ctx["exit_code"] == 0 and not ctx["stderr"]:
                    utils.logger.info("clean")
                    return PASS
                raise TestFailure("unknown failure mode")
        """
        assert _lines(source) == []

    def test_nested_if_and_else_and_elif_branches(self) -> None:
        source = """
            async def claim(ctx, utils):
                if ctx["a"]:
                    if ctx["b"]:
                        return PASS
                    raise TestFailure("b")
                elif ctx["c"]:
                    return PASS
                else:
                    return PASS
        """
        assert _lines(source) == []

    def test_match_arm(self) -> None:
        source = """
            async def claim(ctx, utils):
                match ctx["state"]:
                    case "ready":
                        return PASS
                    case other:
                        raise TestFailure(f"state {other}")
        """
        assert _lines(source) == []

    def test_gate_inside_a_loop_counts(self) -> None:
        source = """
            async def claim(ctx, utils):
                for reading in ctx["readings"]:
                    if reading > 0:
                        return PASS
                raise TestFailure("no positive reading")
        """
        assert _lines(source) == []

    def test_other_returns_and_module_level_pass_are_ignored(self) -> None:
        source = """
            PASS = object()
            def helper():
                return "PASS"
            def other():
                return None
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    return self.test("x", self._claim)
        """
        assert _lines(source) == []


class TestGatedPassAtTheCommandLine:
    def test_seeded_fixture_is_caught_and_clean_fixture_is_not(self) -> None:
        fixtures = Path(__file__).parent / "fixtures" / "hilt_check"
        out = io.StringIO()

        status = HiltCheckCommand(stdout=out, stderr=io.StringIO()).run(
            ["--select", CODE, str(fixtures)]
        )

        assert status == EXIT_VIOLATIONS
        lines = out.getvalue().splitlines()
        assert lines[0].startswith(f"{fixtures / 'seeded_suite.py'}:32:9: {CODE} ")
        assert lines[-1] == "Found 1 violation."
