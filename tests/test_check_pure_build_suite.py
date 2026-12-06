"""``hilt/pure-build-suite``: ``build_suite`` declares one composition and no logic."""

import io
from pathlib import Path
from textwrap import dedent

from hilt_check import SuiteModule, Violation
from hilt_check.cli import EXIT_VIOLATIONS, HiltCheckCommand
from hilt_check.rules.pure_build_suite import PureBuildSuiteRule

CODE = "hilt/pure-build-suite"


def _check(source: str) -> list[Violation]:
    module = SuiteModule(Path("suite.py"), dedent(source))
    return sorted(PureBuildSuiteRule().check(module))


def _lines(source: str) -> list[int]:
    return [violation.line for violation in _check(source)]


class TestPureBuildSuiteFires:
    def test_assignment_before_the_return(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    children = [self.test("a", self._a)]
                    return self.sequence(self.name, children)
        """
        violations = _check(source)

        assert [(v.line, v.column, v.code) for v in violations] == [(4, 9, CODE)]
        assert "Assign statement" in violations[0].message

    def test_branching_between_compositions(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    if self._fast:
                        return self.test("quick", self._quick)
                    return self.parallel(self.name, [self.test("slow", self._slow)])
        """
        violations = _check(source)

        assert [v.line for v in violations] == [4]
        assert "If statement" in violations[0].message

    def test_a_second_top_level_return_is_flagged_on_its_own(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    return self.test("a", self._a)
                    return self.test("b", self._b)
        """
        violations = _check(source)

        assert [v.line for v in violations] == [5]
        assert "more than one return" in violations[0].message

    def test_loop_building_children(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    for port in self._ports:
                        self._children.append(self.test(str(port), self._probe))
                    return self.parallel(self.name, self._children)
        """
        assert _lines(source) == [4]

    def test_conditional_expressions_inside_the_return(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    return self.sequence(
                        self.name,
                        [
                            self.test("a", self._a if self._fast else self._slow),
                            self.test("b", self._b) if self._enabled else self.test("c", self._c),
                        ],
                    )
        """
        assert _lines(source) == [7, 8]

    def test_filtered_comprehensions_lambdas_and_boolean_logic_inside_the_return(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    return self.parallel(
                        self.name,
                        [self.test(n, self._probe) for n in self._names if n and n != "x"],
                    )
        """
        violations = _check(source)
        kinds = [v.message.split(":")[1].split()[0] for v in violations]

        assert kinds == ["ListComp", "BoolOp", "Compare"]
        assert "filters the composition" in violations[0].message

    def test_enumeration_by_unfiltered_comprehension_is_allowed(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    return self.parallel(
                        "stress",
                        [
                            self.test(f"cpu{i}_stress", self._cpu_stress, cpu=i)
                            for i in range(self.cpu_count)
                        ],
                    )
        """
        assert _lines(source) == []

    def test_a_generator_with_a_filter_is_still_flagged(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    return self.parallel(
                        "rails",
                        list(self.test(r, self._rail) for r in self._rails if r.enabled),
                    )
        """
        assert _lines(source) == [6]

    def test_await_and_walrus_inside_the_return(self) -> None:
        source = """
            class Suite(TestComponent):
                async def build_suite(self) -> TestComponent:
                    return self.test((label := await self._label()), self._a)
        """
        kinds = [v.message.split(":")[1].split()[0] for v in _check(source)]

        assert kinds == ["NamedExpr", "Await"]

    def test_docstring_is_allowed_but_a_second_expression_statement_is_not(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    \"\"\"Declare the claims.\"\"\"
                    print("building")
                    return self.test("a", self._a)
        """
        assert _lines(source) == [5]

    def test_transitive_subclasses_are_covered(self) -> None:
        source = """
            class Base(TestComponent): ...
            class Suite(Base):
                def build_suite(self) -> TestComponent:
                    x = 1
                    return self.test("a", self._a)
        """
        assert _lines(source) == [5]


class TestPureBuildSuiteStaysQuiet:
    def test_a_bare_return_has_nothing_to_walk(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    return
        """
        assert _lines(source) == []

    def test_nested_factories_fstrings_and_child_constructors(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    \"\"\"Declare the composition.\"\"\"
                    return self.sequence(
                        self.name,
                        [
                            self.test(f"probe {self._host}", self._probe),
                            self.parallel("sensors", [self.test("t", self._t)]),
                            Child(name="child", ports=self._ports[1:]),
                            -self._weight,
                            self._names[0] + "-suffix",
                        ],
                    )
        """
        assert _lines(source) == []

    def test_only_hilt_classes_are_inspected(self) -> None:
        source = """
            class Builder:
                def build_suite(self):
                    if True:
                        x = 1
                    return x
            def build_suite():
                y = 2
                return y
        """
        assert _lines(source) == []

    def test_other_methods_may_hold_logic(self) -> None:
        source = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    if utils.env.get("FAST"):
                        return {"fast": True}
                    return {"fast": False}
                def build_suite(self) -> TestComponent:
                    return self.test("a", self._a)
        """
        assert _lines(source) == []


_BRIDGE = """
    class Suite(TestComponent):
        def build_suite(self, ctx: Mapping[str, str]) -> TestComponent:
            names = ["flash-target"]
            if ctx["incoming"] == "1.02":
                names.insert(0, "flash-bridge")
            return self.sequence([self.test(name, self._flash, name) for name in names])
"""

_DECLARED_ASSIGN = (
    "logic in build_suite: Assign statement; "
    "build_suite is a table of contents — declare the composition in one return"
)
_DECLARED_IF = (
    "logic in build_suite: If statement; "
    "build_suite is a table of contents — declare the composition in one return"
)


class TestCtxFormPureBuildSuite:
    def test_local_read_and_branch_is_quiet(self) -> None:
        assert _lines(_BRIDGE) == []

    def test_a_docstring_an_annotation_an_unpack_and_an_else_are_quiet(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self, ctx: Mapping[str, str]) -> TestComponent:
                    \"\"\"Bridge image first when this revision cannot take the target.\"\"\"
                    names = ["flash-target"]
                    (image,) = names
                    board: str = image
                    if ctx["incoming"] == "1.02" and image:
                        names.insert(0, "flash-bridge")
                    else:
                        names.append(board)
                    return self.sequence([self.test(name, self._flash, name) for name in names])
        """
        assert _lines(source) == []

    def test_the_second_parameter_need_not_be_named_ctx(self) -> None:
        source = _BRIDGE.replace("ctx: Mapping[str, str]", "state: Mapping[str, str]").replace(
            'ctx["incoming"]', 'state["incoming"]'
        )
        assert _lines(source) == []

    def test_declared_form_reports_that_same_body(self) -> None:
        source = _BRIDGE.replace(
            "def build_suite(self, ctx: Mapping[str, str]) -> TestComponent:",
            "def build_suite(self) -> TestComponent:",
        )
        violations = _check(source)

        assert [violation.message for violation in violations] == [_DECLARED_ASSIGN, _DECLARED_IF]
        assert {violation.code for violation in violations} == {CODE}

    def test_a_default_or_a_third_parameter_stays_declared(self) -> None:
        optional = _BRIDGE.replace("ctx: Mapping[str, str]", "ctx: Mapping[str, str] = {}")
        third = _BRIDGE.replace("ctx: Mapping[str, str]", "ctx: Mapping[str, str], extra: object")
        keyword = """
            class Suite(TestComponent):
                def build_suite(self, *, ctx: Mapping[str, str]) -> TestComponent:
                    names = ["flash-target"]
                    return self.sequence(names)
        """
        star = """
            class Suite(TestComponent):
                def build_suite(self, ctx: Mapping[str, str], *extra: object) -> TestComponent:
                    names = ["flash-target"]
                    return self.sequence(names)
        """
        double = """
            class Suite(TestComponent):
                def build_suite(self, ctx: Mapping[str, str], **extra: object) -> TestComponent:
                    names = ["flash-target"]
                    return self.sequence(names)
        """

        assert [violation.message for violation in _check(optional)] == [
            _DECLARED_ASSIGN,
            _DECLARED_IF,
        ]
        assert [violation.message for violation in _check(third)] == [
            _DECLARED_ASSIGN,
            _DECLARED_IF,
        ]
        assert [violation.message for violation in _check(keyword)] == [_DECLARED_ASSIGN]
        assert [violation.message for violation in _check(star)] == [_DECLARED_ASSIGN]
        assert [violation.message for violation in _check(double)] == [_DECLARED_ASSIGN]

    def test_self_assignment_augmented_assignment_and_a_loop_stay_flagged(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self, ctx: Mapping[str, str]) -> TestComponent:
                    self._children = [self.test("a", self._a)]
                    count = 1
                    count += 1
                    for name in ctx["names"]:
                        pass
                    return self.test("a", self._a)
        """
        kinds = [violation.message.split(":")[1].split()[0] for violation in _check(source)]

        assert kinds == ["Assign", "AugAssign", "For"]

    def test_await_walrus_filter_conditional_and_a_snapshot_write_stay_flagged(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self, ctx: Mapping[str, str]) -> TestComponent:
                    if (chosen := ctx["incoming"]):
                        probe = self._fast if self._quick else self._slow
                    ctx["incoming"] = "1.02"
                    ctx.update({"incoming": "1.02"})
                    update(ctx)
                    ops["clear"]()
                    return self.sequence(
                        [
                            self.test(name, self._flash, name)
                            for name in ctx["names"]
                            if name and name != "x"
                        ],
                        ready=(await self._ready),
                        label=(tag := "bridge"),
                    )
        """
        kinds = [violation.message.split(":")[1].split()[0] for violation in _check(source)]

        assert kinds == [
            "NamedExpr",
            "IfExp",
            "Assign",
            "Expr",
            "Expr",
            "ListComp",
            "BoolOp",
            "Compare",
            "Await",
            "NamedExpr",
        ]

    def test_a_statement_after_the_return_and_a_second_return_stay_flagged(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self, ctx: Mapping[str, str]) -> TestComponent:
                    return
                    leftover = self.test("b", self._b)
                    return self.test("c", self._c)
        """
        violations = _check(source)

        assert [violation.line for violation in violations] == [5, 6]
        assert "Assign statement" in violations[0].message
        assert "more than one return" in violations[1].message

    def test_a_snapshot_write_nested_in_an_expression_is_flagged(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self, state: Mapping[str, str]) -> TestComponent:
                    saved = state.pop("incoming")
                    names = ["flash-target"]
                    names.insert(0, state.pop("bridge"))
                    if state.setdefault("incoming", "1.02") == "1.02":
                        names.append(saved)
                    copied = update(mapping=state)
                    return self.test("a", self._a, note=state.update({"incoming": copied}))
        """
        kinds = [violation.message.split(":")[1].split()[0] for violation in _check(source)]

        assert kinds == ["call", "call", "call", "call", "call"]
        assert all("writes the snapshot" in violation.message for violation in _check(source))

    def test_popping_a_local_list_is_not_a_snapshot_write(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self, ctx: Mapping[str, str]) -> TestComponent:
                    names = ["flash-target"]
                    names.pop()
                    return self.sequence([self.test(name, self._flash, name) for name in names])
        """
        assert _lines(source) == []

    def test_a_bare_annotation_is_not_a_name(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self, ctx: Mapping[str, str]) -> TestComponent:
                    children: list[TestComponent]
                    return self.test("a", self._a)
        """
        assert [violation.message.split(":")[1].split()[0] for violation in _check(source)] == [
            "AnnAssign"
        ]


class TestPureBuildSuiteAtTheCommandLine:
    def test_seeded_fixture_is_caught_and_clean_fixture_is_not(self) -> None:
        fixtures = Path(__file__).parent / "fixtures" / "hilt_check"
        out = io.StringIO()

        status = HiltCheckCommand(stdout=out, stderr=io.StringIO()).run(
            ["--select", CODE, str(fixtures)]
        )

        assert status == EXIT_VIOLATIONS
        lines = out.getvalue().splitlines()
        assert lines[0].startswith(f"{fixtures / 'seeded_suite.py'}:26:9: {CODE} ")
        assert lines[-1] == "Found 1 violation."
