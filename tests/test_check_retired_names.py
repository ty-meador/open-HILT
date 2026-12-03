"""``hilt/retired-names``: ``self.case``, ``self.group``, and ``utils.ctx`` name the replacement.

Issue #110 removed the two composition names and issue #173 removed ``utils.ctx``, none
with a deprecation shim. The rule exists so a suite written against the old vocabulary
fails the gate with a message that says what to write, rather than with an
``AttributeError`` at composition time or, for ``utils.ctx``, in the middle of a run.
"""

import io
from pathlib import Path
from textwrap import dedent

from hilt_check import SuiteModule, Violation
from hilt_check.cli import EXIT_VIOLATIONS, HiltCheckCommand
from hilt_check.rules.retired_names import RetiredNamesRule

CODE = "hilt/retired-names"


def _check(source: str) -> list[Violation]:
    module = SuiteModule(Path("suite.py"), dedent(source))
    return sorted(RetiredNamesRule().check(module))


def _lines(source: str) -> list[int]:
    return [violation.line for violation in _check(source)]


class TestRetiredNamesFire:
    def test_case_names_test_as_the_replacement(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    return self.case("x", self._x)
        """
        violations = _check(source)

        assert [(v.line, v.column, v.code) for v in violations] == [(4, 16, CODE)]
        assert "case() was retired" in violations[0].message
        assert "test()" in violations[0].message

    def test_group_names_parallel_as_the_replacement(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    return self.group("x", [self.test("y", self._y)])
        """
        violations = _check(source)

        assert [(v.line, v.column) for v in violations] == [(4, 16)]
        assert "group() was retired" in violations[0].message
        assert "parallel()" in violations[0].message

    def test_nested_and_keyword_spellings_are_all_caught(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    return self.sequence(
                        self.name,
                        [
                            self.case(name="a", fn=self._a),
                            self.group("b", [self.case("c", self._c)]),
                        ],
                    )
        """
        assert _lines(source) == [7, 8, 8]

    def test_a_renamed_receiver_still_counts(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(this) -> TestComponent:
                    return this.case("x", this._x)
        """
        assert _lines(source) == [4]

    def test_transitive_subclasses_are_covered(self) -> None:
        source = """
            class Base(TestComponent):
                pass

            class Derived(Base):
                def build_suite(self) -> TestComponent:
                    return self.group("x", [])
        """
        assert _lines(source) == [7]


class TestRetiredNamesStaySilent:
    def test_the_live_vocabulary_is_clean(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    return self.sequence(
                        self.name,
                        [
                            self.test("a", self._a),
                            self.parallel("b", [self.test("c", self._c)]),
                        ],
                    )
        """
        assert _lines(source) == []

    def test_regex_match_group_is_not_a_composition(self) -> None:
        source = """
            class Suite(TestComponent):
                async def _version(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    match = re.search(r"v(\\d+)", ctx["banner"])
                    if match.group(1) == "2":
                        return PASS
                    raise TestFailure("version", "2", match.group(1))
        """
        assert _lines(source) == []

    def test_other_receivers_and_class_bodies_are_ignored(self) -> None:
        source = """
            class Suite(TestComponent):
                dangling = object.case("x", None)
                def build_suite(self) -> TestComponent:
                    return other.group("x", [])
                def factory(*args) -> TestComponent:
                    return args[0].case("z", None)
        """
        assert _lines(source) == []

    def test_non_hilt_classes_are_ignored(self) -> None:
        source = """
            class Plain:
                def build_suite(self):
                    return self.case("x", self._x)
        """
        assert _lines(source) == []


class TestRetiredCtxAttributeFires:
    """``utils.ctx`` is found on the services object however the signature spells it."""

    def test_a_claim_that_takes_ctx_and_still_reads_the_attribute(self) -> None:
        source = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    return {"reading_c": 40.0}
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    if utils.ctx["reading_c"] <= 70.0:
                        return PASS
                    raise TestFailure("over limit", "<= 70", str(ctx["reading_c"]))
        """
        violations = _check(source)

        assert [(v.line, v.column, v.code) for v in violations] == [(6, 12, CODE)]
        assert "utils.ctx was retired in 2.0.0" in violations[0].message
        assert "(self, ctx, utils)" in violations[0].message

    def test_a_method_still_in_the_1x_shape(self) -> None:
        source = """
            class Suite(TestComponent):
                async def _annotated(self, services: TestUtils) -> Verdict:
                    return services.ctx["ip"]
                async def _named(self, utils) -> Verdict:
                    return utils.ctx["ip"]
                async def _extra(self, services: "TestUtils[RailCtx]", rail: str) -> Verdict:
                    return services.ctx[rail]
        """
        assert _lines(source) == [4, 6, 8]

    def test_the_services_position_decides_when_nothing_else_names_it(self) -> None:
        source = """
            class Suite(TestComponent):
                def __init__(self, *, name: str) -> None:
                    super().__init__(name=name)
                    self.use_survey(self._snapshot)
                def build_suite(self) -> TestComponent:
                    return self.test("x", self._claim)
                async def configure(self, services: Services) -> dict[str, Any]:
                    return {"ip": services.ctx.get("ip")}
                async def cleanup(self, data: RailCtx, services: Services) -> None:
                    services.ctx["shell"].close()
                async def _claim(self, data: RailCtx, services: Services):
                    return services.ctx["ip"]
                async def _snapshot(self, data: RailCtx, services: Services) -> object:
                    return dict(services.ctx)
        """
        assert _lines(source) == [9, 11, 13, 15]

    def test_a_staticmethod_takes_utils_in_its_second_parameter(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    return self.test("x", self._claim)
                @staticmethod
                async def _claim(ctx: dict[str, Any], services: object) -> Verdict:
                    return services.ctx["reading_c"]
        """
        assert _lines(source) == [7]

    def test_a_classmethod_keeps_cls_and_takes_utils_after_ctx(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    return self.test("x", self._claim)
                @classmethod
                async def _claim(cls, ctx: dict[str, Any], services: object) -> Verdict:
                    return services.ctx["reading_c"]
        """
        assert _lines(source) == [7]

    def test_setup_is_told_it_has_no_ctx_to_read(self) -> None:
        source = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    utils.ctx["session"] = await self._login(utils)
                    return {}
        """
        violations = _check(source)

        assert [(v.line, v.column) for v in violations] == [(4, 9)]
        assert "configure() receives no ctx" in violations[0].message
        assert "(self, ctx, utils)" not in violations[0].message

    def test_helpers_writes_and_every_spelling_of_the_annotation(self) -> None:
        source = """
            class Suite(TestComponent):
                def _helper(self, rail: str, *, tools: hilt.TestUtils[RailCtx]) -> float:
                    return tools.ctx[rail]
                async def _claim(self, ctx: RailCtx, utils: TestUtils) -> Verdict:
                    utils.ctx["reading"] = 1.0
                    utils.ctx.update(attempts=1)
                    return PASS if "rail" in utils.ctx else self._helper("rail", tools=utils)
        """
        assert _lines(source) == [4, 6, 7, 8]


class TestRetiredCtxAttributeStaysSilent:
    def test_the_ctx_argument_and_other_objects_are_clean(self) -> None:
        source = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    ctx = {"rail": "on"}
                    return ctx
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    if ctx["rail"] and self._probe.ctx and node.value.ctx:
                        return PASS
                    raise TestFailure("rail", "on", str(ctx.get("rail")))
        """
        assert _lines(source) == []

    def test_a_parameter_nothing_marks_as_the_services_object(self) -> None:
        source = """
            class Suite(TestComponent):
                def _helper(self, probe: Probe, note: "not an annotation") -> object:
                    return probe.ctx or note.ctx
                def _static(*args) -> object:
                    return args[0].ctx
        """
        assert _lines(source) == []

    def test_the_attribute_outside_a_hilt_class_is_ignored(self) -> None:
        source = """
            class Plain:
                async def _claim(self, utils: TestUtils) -> Verdict:
                    return utils.ctx["ip"]
        """
        assert _lines(source) == []


class TestRetiredNamesAtTheCommandLine:
    def test_seeded_fixture_is_caught_and_clean_fixture_is_not(self) -> None:
        fixtures = Path(__file__).parent / "fixtures" / "hilt_check"
        out = io.StringIO()

        status = HiltCheckCommand(stdout=out, stderr=io.StringIO()).run(
            ["--select", CODE, str(fixtures)]
        )

        assert status == EXIT_VIOLATIONS
        lines = out.getvalue().splitlines()
        assert lines[0].startswith(f"{fixtures / 'seeded_suite.py'}:27:16: {CODE} ")
        assert lines[-1] == "Found 1 violation."
